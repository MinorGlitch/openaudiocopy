"""Display delivery remains bounded and independent of the UI event queue."""

import wave
from collections.abc import Callable
from pathlib import Path
from threading import Event, Thread

import pytest
from PySide6.QtCore import QObject, QThread, QTimer
from PySide6.QtWidgets import QFileDialog
from pytestqt.qtbot import QtBot
from support.playback import Output
from support.windows import record_finished

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.editor.audio import AudioPiece, AudioSnapshot
from openaudiocopy.core.spectral import (
    BALANCED,
    analyze_overview,
    analyze_peaks,
    rasterize,
)
from openaudiocopy.playback.service import PlaybackService
from openaudiocopy.ui.editor import view as view_module
from openaudiocopy.ui.editor.analysis import (
    DisplayStream,
    ViewData,
    ViewRequest,
    ViewStrip,
    analyze_view,
)
from openaudiocopy.ui.editor.canvas_export import CanvasExport
from openaudiocopy.ui.editor.progress import WorkerProgress
from openaudiocopy.ui.editor.view import AudioView
from openaudiocopy.ui.editor.window import EditorWindow


class RepeatingAudio:
    frames = 44_100 * 2

    def read(self, start: int, count: int, cancel: CancellationToken) -> bytes:
        cancel.check()
        return b"\x33\x22\x11\x44" * count


def request() -> ViewRequest:
    source = RepeatingAudio()
    audio = AudioSnapshot((AudioPiece(source, 0, source.frames),))
    return ViewRequest(audio, 0, audio.frames, BALANCED, "linear")


def test_display_strips_have_the_same_numbers_as_complete_analysis() -> None:
    view = request()
    cancel = CancellationToken()
    strips: list[ViewStrip] = []
    data = analyze_view(view, cancel, strips.append)
    peaks = analyze_peaks(view.audio, view.first, view.end, 1024, cancel)
    spectrum = analyze_overview(
        view.audio, view.settings, view.first, view.end, 1024, cancel
    )
    image = rasterize(spectrum, 220, cancel=cancel)

    assert data.peaks == peaks
    assert data.image == image
    assert data.columns == tuple(
        spectrum.frame_range(i) for i in range(spectrum.columns)
    )
    assert strips[0].peaks is not None
    assert strips[-1].image is not None
    assert all(strip.request == view for strip in strips)
    assert len(strips) > 2


def test_full_display_queue_can_be_cancelled_without_ui_consumption() -> None:
    stream = DisplayStream()
    cancel = CancellationToken()
    strip = ViewStrip(request())
    for _ in range(8):
        stream.publish(strip, cancel)
    entered = Event()
    cancelled = Event()

    def publish() -> None:
        entered.set()
        try:
            stream.publish(strip, cancel)
        except JobCancelled:
            cancelled.set()

    worker = Thread(target=publish)
    worker.start()
    assert entered.wait(1)
    cancel.cancel()
    worker.join(1)
    assert not worker.is_alive()
    assert cancelled.is_set()


def test_progress_keeps_only_the_latest_update(qtbot: QtBot) -> None:
    parent = QObject()
    updates: list[tuple[str, int, int]] = []

    def update(stage: str, done: int, total: int) -> None:
        updates.append((stage, done, total))

    progress = WorkerProgress(parent, update)
    progress.start()

    def report() -> None:
        for frame in range(10_000):
            progress.report("Processing", frame, 10_000)

    worker = Thread(target=report)
    worker.start()
    worker.join(2)
    assert not worker.is_alive()
    assert updates == []
    progress.flush()
    assert updates == [("Processing", 9999, 10_000)]
    progress.stop()
    qtbot.wait(110)
    assert len(updates) == 1


class Audio:
    def __init__(self, frames: int = 12000, value: bytes = b"\x01\x20\x02\x40") -> None:
        self.frames = frames
        self.value = value

    def read(self, start: int, count: int, cancel: CancellationToken) -> bytes:
        cancel.check()
        assert 0 <= start <= start + count <= self.frames
        return self.value * count


def snapshot(value: bytes = b"\x01\x20\x02\x40") -> AudioSnapshot:
    audio = Audio(value=value)
    return AudioSnapshot((AudioPiece(audio, 0, audio.frames),))


def view(qtbot: QtBot) -> AudioView:
    result = AudioView()
    result.resize(1100, 700)

    def close() -> None:
        result.shutdown()
        qtbot.waitUntil(lambda: not result.busy)

    qtbot.addWidget(result, before_close_func=lambda _widget: close())
    result.show()
    return result


def test_stale_failure_cannot_replace_cached_view_status(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    widget = view(qtbot)
    widget.set_audio(snapshot(), reset=True)
    qtbot.waitUntil(lambda: not widget.busy)
    complete = widget.canvas.data
    assert complete is not None
    expected_status = widget.status.text()
    entered = Event()
    release = Event()

    def failing_request(
        request: ViewRequest,
        cancel: CancellationToken,
        publish: Callable[[ViewStrip], None] | None = None,
    ) -> ViewData:
        entered.set()
        assert release.wait(3)
        # An IO error can arrive at the same time as cancellation; it belongs
        # to this old request, not a cached view subsequently selected by the user.
        raise OSError("Old request read failure")

    monkeypatch.setattr(view_module, "analyze_view", failing_request)
    widget.set_range(2000, 4000)
    qtbot.waitUntil(entered.is_set)
    try:
        widget.show_all()
        assert widget.canvas.data is complete
        assert widget.status.text() == expected_status
    finally:
        release.set()
    qtbot.waitUntil(lambda: not widget.busy)
    assert widget.canvas.data is complete
    assert widget.status.text() == expected_status


def test_cross_file_reset_rejects_buffered_strips_from_previous_audio(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    widget = view(qtbot)
    first = snapshot()
    second = snapshot(b"\x03\x10\x04\x30")
    widget.set_audio(first, reset=True)
    widget._updates.stop()
    qtbot.waitUntil(lambda: widget._stream is not None and widget._stream._queue.full())
    accepted: list[str] = []
    add_strip = widget.canvas.add_strip

    def record(strip: ViewStrip) -> None:
        accepted.append(strip.request.audio.identifier)
        add_strip(strip)

    monkeypatch.setattr(widget.canvas, "add_strip", record)
    widget.set_audio(second, reset=True)
    assert widget.canvas.data is None
    assert widget.canvas._fallback is None
    qtbot.waitUntil(lambda: not widget.busy)
    assert widget.canvas.data is not None
    assert widget.canvas.data.request.audio is second
    assert accepted and set(accepted) == {second.identifier}
    assert all(key[0] == second.identifier for key in widget._cache)


def test_close_releases_a_worker_blocked_by_display_backpressure(qtbot: QtBot) -> None:
    widget = view(qtbot)
    widget.set_audio(snapshot(), reset=True)
    widget._updates.stop()
    qtbot.waitUntil(lambda: widget._stream is not None and widget._stream._queue.full())
    assert not widget.shutdown()
    qtbot.waitUntil(lambda: not widget.busy)
    assert widget.audio is None
    assert widget.canvas.data is None
    assert widget._stream is None
    assert not widget._updates.isActive()


def test_editor_png_export_runs_off_ui_and_close_can_cancel_it(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = PlaybackService(output_factory=Output)
    path = tmp_path / "source.wav"
    with wave.open(str(path), "wb") as output:
        output.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
        output.writeframes(b"\x01\x20\x02\x40" * 12000)
    dialog = EditorWindow(path, service)
    dialog_finished = record_finished(dialog)
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(lambda: dialog.document is not None and not dialog.busy)
    destination = tmp_path / "export.png"
    monkeypatch.setattr(
        QFileDialog, "getSaveFileName", lambda *_args: (str(destination), "PNG images")
    )
    entered = Event()
    release = Event()
    threads: list[QThread] = []

    def write(snapshot: CanvasExport, path: Path, cancel: CancellationToken) -> None:
        threads.append(QThread.currentThread())
        entered.set()
        while not release.wait(0.005):
            cancel.check()
        cancel.check()

    monkeypatch.setattr("openaudiocopy.ui.editor.canvas_export.write_export", write)
    ticks: list[int] = []
    timer = QTimer(dialog)
    timer.setInterval(5)
    timer.timeout.connect(lambda: ticks.append(1))
    timer.start()
    try:
        dialog.export_spectrogram()
        qtbot.waitUntil(entered.is_set)
        qtbot.waitUntil(lambda: len(ticks) >= 3)
        assert threads[0] is not dialog.thread()
        assert dialog.view.canvas.data is not None
        dialog.reject()
        qtbot.waitUntil(lambda: bool(dialog_finished))
        assert not destination.exists()
    finally:
        release.set()
        dialog.reject()
        qtbot.waitUntil(lambda: bool(dialog_finished))
        qtbot.waitUntil(service.shutdown)


@pytest.mark.perf
def test_full_album_stream_keeps_ui_timer_running(qtbot: QtBot) -> None:
    import time

    widget = view(qtbot)
    audio = Audio(frames=54 * 60 * 44100)
    source = AudioSnapshot((AudioPiece(audio, 0, audio.frames),))
    ticks: list[float] = []
    timer = QTimer(widget)
    timer.setInterval(5)
    timer.timeout.connect(lambda: ticks.append(time.monotonic()))
    timer.start()
    started = time.monotonic()
    widget.set_audio(source, reset=True)
    qtbot.waitUntil(lambda: bool(widget.canvas._peak_columns), timeout=10000)
    assert widget.busy
    qtbot.waitUntil(lambda: not widget.busy, timeout=15000)
    timer.stop()
    assert widget.canvas.data is not None
    assert len(ticks) >= 20
    intervals = [
        second - first
        for first, second in zip([started] + ticks[:-1], ticks, strict=True)
    ]
    assert max(intervals) < 0.5, f"UI callback blocked for {max(intervals):.3f}s"
    print(
        f"Full-album UI probe: {len(ticks)} callbacks, worst gap {max(intervals):.3f}s"
    )


def test_pop_completion_keeps_navigation_and_manual_pop_choice_stops_following(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openaudiocopy.core.editor.effects import Pop
    from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
    from openaudiocopy.core.playback.model import PlaybackState
    from openaudiocopy.ui.task_runner import TaskResult

    path = tmp_path / "navigation.wav"
    with wave.open(str(path), "wb") as output:
        output.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
        output.writeframes(b"\x01\x20\x02\x40" * 12000)
    audio_output = Output()
    audio_output.stalled = True
    service = PlaybackService(output_factory=lambda: audio_output)
    dialog = EditorWindow(path, service)
    dialog_finished = record_finished(dialog)
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(lambda: dialog.document is not None and not dialog.busy)
    position = [2500]
    monkeypatch.setattr(service, "current_position", lambda: position[0])
    try:
        dialog.play()
        qtbot.waitUntil(lambda: audio_output.thread != 0)
        assert service.busy
        # The real playback operation remains pending; only its display clock is
        # controlled so this probe covers navigation without wall-clock races.
        service.state = PlaybackState.PLAYING
        dialog.view.set_range(1000, 5000, user=False)
        dialog.select(2000, 2200)
        assert dialog.follow_playback and dialog.transport.follow_button.isChecked()

        dialog._operation = "pops"
        dialog.task_finished(
            TaskResult(
                value=(
                    Pop(
                        SampleRange(
                            SampleFramePosition(3000), SampleFramePosition(3004)
                        ),
                        0,
                    ),
                    Pop(
                        SampleRange(
                            SampleFramePosition(9000), SampleFramePosition(9004)
                        ),
                        1,
                    ),
                )
            )
        )
        assert (dialog.view.canvas.first, dialog.view.canvas.end) == (1000, 5000)
        assert dialog.view.canvas.selection == (2000, 2200)
        assert dialog.pop_choices.currentIndex() == -1
        assert dialog.follow_playback

        dialog.pop_choices.activated.emit(1)
        assert dialog.view.canvas.selection == (9000, 9004)
        assert (
            not dialog.follow_playback
            and not dialog.transport.follow_button.isChecked()
        )
        inspected = dialog.view.canvas.first, dialog.view.canvas.end
        position[0] = 11500
        service.state = PlaybackState.PLAYING
        dialog.update_playhead()
        assert (dialog.view.canvas.first, dialog.view.canvas.end) == inspected
        assert dialog.view.canvas.playhead == 11500
        assert service.busy

        dialog.transport.follow_button.setChecked(True)
        assert dialog.follow_playback
        assert dialog.view.canvas.first <= 11500 < dialog.view.canvas.end
        assert (dialog.view.canvas.first, dialog.view.canvas.end) != inspected
        assert dialog.view.canvas.selection == (9000, 9004)
    finally:
        dialog.reject()
        qtbot.waitUntil(lambda: bool(dialog_finished))
        qtbot.waitUntil(service.shutdown)
