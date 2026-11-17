"""Display delivery remains bounded and independent of the UI event queue."""

from threading import Event, Thread

from PySide6.QtCore import QObject
from pytestqt.qtbot import QtBot

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.editor.audio import AudioPiece, AudioSnapshot
from openaudiocopy.core.spectral import (
    BALANCED,
    analyze_overview,
    analyze_peaks,
    rasterize,
)
from openaudiocopy.ui.editor.analysis import (
    DisplayStream,
    ViewRequest,
    ViewStrip,
    analyze_view,
)
from openaudiocopy.ui.editor.progress import WorkerProgress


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
