from collections.abc import Iterator
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from queue import Empty, Queue
from threading import Event, get_ident

import pytest
from playback.test_playback import Output
from PySide6.QtCore import QTimer
from pytestqt.qtbot import QtBot

from openaudiocopy.core.models.pcm import CD_PCM, PcmFormat
from openaudiocopy.core.recording.model import RecordingSettings, RecordingState
from openaudiocopy.demo.recording import VirtualInput
from openaudiocopy.recording.files import RecordingFile
from openaudiocopy.recording.service import RecordingService

from .test_session import pcm, read


class Input:
    def __init__(self) -> None:
        self.blocks: Queue[bytes | Exception] = Queue()
        self.thread = 0
        self.closed = False

    def open(self, identifier: str, format: PcmFormat) -> None:
        self.thread = get_ident()

    def available_bytes(self) -> int:
        with self.blocks.mutex:
            if any(isinstance(value, Exception) for value in self.blocks.queue):
                raise OSError("Input disconnected")
            return sum(
                len(value) for value in self.blocks.queue if isinstance(value, bytes)
            )

    def read(self, maximum: int) -> bytes:
        assert self.thread == get_ident()
        try:
            value = self.blocks.get_nowait()
        except Empty:
            return b""
        if isinstance(value, Exception):
            raise value
        assert len(value) <= maximum
        return value

    def close(self) -> None:
        assert self.thread == get_ident()
        self.closed = True


def same[T](value: T) -> T:
    return value


@contextmanager
def capture(qtbot: QtBot) -> Iterator[RecordingService]:
    service = RecordingService()
    try:
        yield service
    finally:
        service.shutdown()
        qtbot.waitUntil(lambda: not service.busy, timeout=10000)
        qtbot.waitUntil(lambda: not service._timer.isActive())


def test_partial_input_buffers_pause_resume_and_repeated_runs(
    qtbot: QtBot, tmp_path: Path
) -> None:
    with capture(qtbot) as service:
        for run in range(2):
            source, output = Input(), Output()
            target = tmp_path / f"take-{run}.wav"
            service.start(
                RecordingSettings(target, history_seconds=1),
                "input",
                partial(same, source),
                partial(same, output),
                monitor=True,
                volume=0.2,
            )
            data = pcm(1, 10)
            for block in (data[:3], data[3:17], data[17:]):
                source.blocks.put(block)
            qtbot.waitUntil(lambda: service.status.history_frames == 10)
            service.command("record")
            qtbot.waitUntil(lambda: service.status.state == RecordingState.RECORDING)
            source.blocks.put(pcm(11, 10))
            qtbot.waitUntil(lambda: service.status.frames == 20)
            service.command("pause")
            qtbot.waitUntil(lambda: service.status.state == RecordingState.PAUSED)
            source.blocks.put(pcm(21, 5))
            qtbot.waitUntil(lambda: service.status.received_frames == 25)
            service.command("resume")
            qtbot.waitUntil(lambda: service.status.state == RecordingState.RECORDING)
            source.blocks.put(pcm(26, 4))
            qtbot.waitUntil(lambda: service.status.frames == 24)
            service.command("stop")
            qtbot.waitUntil(lambda: not service._timer.isActive())
            assert source.closed and output.closed
            assert source.thread != get_ident()
            assert output.thread == source.thread
            assert output.level == 0.2
            assert read(target) == pcm(1, 20) + pcm(26, 4)
            assert service.status.state == RecordingState.COMPLETE


@pytest.mark.parametrize("failure", [b"x", OSError("Input disconnected")])
def test_partial_frame_or_disconnect_keeps_only_received_complete_frames(
    qtbot: QtBot, tmp_path: Path, failure: bytes | Exception
) -> None:
    source = Input()
    with capture(qtbot) as service:
        target = tmp_path / "partial.wav"
        service.start(
            RecordingSettings(target), "input", lambda: source, Output, record=True
        )
        source.blocks.put(pcm(1, 10))
        qtbot.waitUntil(lambda: service.status.frames == 10)
        source.blocks.put(failure)
        service.command("stop")
        qtbot.waitUntil(lambda: not service._timer.isActive())
        assert service.status.state == RecordingState.FAILED
        assert source.closed
        assert read(target) == pcm(1, 10)


def test_monitor_failure_does_not_change_recorded_audio(
    qtbot: QtBot, tmp_path: Path
) -> None:
    source, output = Input(), Output()
    output.fail = True
    warnings = []
    with capture(qtbot) as service:
        service.warning.connect(warnings.append)
        target = tmp_path / "monitor.wav"
        service.start(
            RecordingSettings(target),
            "input",
            lambda: source,
            lambda: output,
            record=True,
            monitor=True,
        )
        source.blocks.put(pcm(1, 10))
        qtbot.waitUntil(lambda: bool(warnings))
        source.blocks.put(pcm(11, 10))
        qtbot.waitUntil(lambda: service.status.frames == 20)
        service.command("stop")
        qtbot.waitUntil(lambda: not service._timer.isActive())
        assert read(target) == pcm(1, 20)
        assert service.status.state == RecordingState.COMPLETE


def test_disk_work_never_blocks_gui_and_shutdown_waits_for_publication(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered, release = Event(), Event()
    original = RecordingFile.finish
    writer_threads = []

    def blocked(self: RecordingFile) -> Path:
        writer_threads.append(get_ident())
        entered.set()
        assert release.wait(5)
        return original(self)

    monkeypatch.setattr(RecordingFile, "finish", blocked)
    ticks = []
    timer = QTimer()
    timer.setInterval(5)
    timer.timeout.connect(lambda: ticks.append(1))
    source = Input()
    with capture(qtbot) as service:
        target = tmp_path / "slow.wav"
        service.start(
            RecordingSettings(target), "input", lambda: source, Output, record=True
        )
        source.blocks.put(pcm(1, 100))
        qtbot.waitUntil(lambda: service.status.frames == 100)
        service.command("stop")
        qtbot.waitUntil(entered.is_set)
        try:
            assert not service.shutdown()
            timer.start()
            qtbot.waitUntil(lambda: len(ticks) >= 5)
            assert service.busy
            assert source.closed
            assert writer_threads[0] not in (get_ident(), source.thread)
        finally:
            release.set()
            timer.stop()
        qtbot.waitUntil(lambda: not service._timer.isActive())
        assert read(target) == pcm(1, 100)


def test_virtual_input_is_chunk_independent_and_faults_are_explicit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [1.0]
    monkeypatch.setattr("openaudiocopy.demo.recording.time.monotonic", lambda: now[0])
    source = VirtualInput("Input disconnected")
    source.open("virtual-input", CD_PCM)
    now[0] += 3
    blocks = [source.read(64), source.read(16)]
    import struct

    expected = b"".join(
        struct.pack("<hh", (n % 200 - 100) * 163, (n % 317 - 158) * 81)
        for n in range(20)
    )
    assert b"".join(blocks) == expected
    with pytest.raises(OSError, match="disconnected"):
        for _ in range(100):
            source.read(32768)
    source.close()
