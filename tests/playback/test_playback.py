"""Playback lifecycle tests use deterministic PCM and a clocked output."""

import struct
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from threading import Event, get_ident

from pytestqt.qtbot import QtBot

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.playback.buffer import PcmBuffer
from openaudiocopy.core.playback.model import PlaybackState, Playlist
from openaudiocopy.playback.service import PlaybackService


def region(start: int, end: int) -> SampleRange:
    return SampleRange(SampleFramePosition(start), SampleFramePosition(end))


class Source:
    def __init__(self, frames: int = 100000) -> None:
        self.pcm = b"".join(
            struct.pack("<hh", i % 32000, -i % 32000) for i in range(frames)
        )
        self.opens = 0
        self.active = 0
        self.threads: set[int] = set()
        self.released = Event()
        self.block = False
        self.fail = False

    def stream(
        self,
        ranges: tuple[SampleRange, ...],
        cancel: CancellationToken,
        consume: Callable[[bytes], None],
    ) -> None:
        self.opens += 1
        self.active += 1
        assert self.active == 1
        self.threads.add(get_ident())
        try:
            if self.block:
                while not self.released.wait(0.01):
                    pass  # Deliberately emulate a non-interruptible native read.
            cancel.check()
            if self.fail:
                raise OSError("Disc changed")
            for part in ranges:
                for start in range(part.start, part.end, 1024):
                    consume(self.pcm[start * 4 : min(part.end, start + 1024) * 4])
        finally:
            self.active -= 1


class Output:
    def __init__(self) -> None:
        self.pcm = bytearray()
        self.consumed = 0
        self.closed = False
        self.thread = 0
        self.stalled = False
        self.fail = False
        self.level = 0.0

    def open(self, device_id: str, volume: float) -> None:
        self.thread = get_ident()
        self.level = volume

    def write(self, pcm: bytes) -> int:
        assert self.thread == get_ident()
        if self.fail:
            raise OSError("Output disconnected")
        count = min(400, len(pcm))
        if self.stalled:
            return 0
        self.pcm.extend(pcm[:count])
        return count

    def position(self) -> int:
        self.consumed = len(self.pcm) // 4
        return self.consumed

    def drained(self) -> bool:
        return not self.stalled

    def volume(self, value: float) -> None:
        self.level = value

    def close(self) -> None:
        assert self.thread == get_ident()
        self.closed = True


@contextmanager
def player(qtbot: QtBot) -> Iterator[tuple[PlaybackService, list[Output]]]:
    outputs = []

    def factory() -> Output:
        output = Output()
        outputs.append(output)
        return output

    service = PlaybackService(output_factory=factory)
    try:
        yield service, outputs
    finally:
        service.stop()
        qtbot.waitUntil(lambda: not service.busy, timeout=5000)
        qtbot.waitUntil(service.shutdown, timeout=5000)


def test_playlist_joins_only_contiguous_audio_and_maps_seeks() -> None:
    playlist = Playlist(
        (region(10, 20), region(20, 30), region(50, 60)), ("a", "b", "c")
    )
    assert playlist.frames == 30
    assert playlist.locate(20) == (2, 50)
    assert playlist.remaining(5) == (region(15, 30), region(50, 60))
    assert playlist.remaining(30) == ()


def test_bounded_buffer_partial_takes() -> None:
    buffer = PcmBuffer(16)
    buffer.put(b"12345678", CancellationToken())
    assert buffer.take(5) == b"1234"
    assert buffer.take(16) == b"5678"
    assert buffer.status == (False, "", 0)
    buffer.finish()
    assert buffer.status == (True, "", 0)


def test_exact_selected_ranges_and_thread_ownership(qtbot: QtBot) -> None:
    source = Source()
    with player(qtbot) as (service, outputs):
        service.play(
            source, Playlist((region(20, 500), region(1500, 2200)), ("A", "B"))
        )
        qtbot.waitUntil(lambda: bool(outputs) and not service.busy)
        assert bytes(outputs[0].pcm) == source.pcm[80:2000] + source.pcm[6000:8800]
        assert outputs[0].thread != get_ident()
        assert outputs[0].thread not in source.threads
        assert source.active == 0
        assert service.state == PlaybackState.STOPPED
        assert service.source is None
        assert service.playlist is None


def test_pause_releases_source_and_resume_uses_consumed_position(qtbot: QtBot) -> None:
    source = Source()
    with player(qtbot) as (service, outputs):
        service.play(source, Playlist((region(0, 100000),), ("A",)))
        qtbot.waitUntil(lambda: bool(outputs) and len(outputs[0].pcm) >= 800)
        service.pause()
        qtbot.waitUntil(lambda: service.state == PlaybackState.PAUSED)
        paused = service.position
        assert source.active == 0
        assert outputs[0].closed
        assert service.source is source
        service.pause()
        qtbot.waitUntil(lambda: len(outputs) == 2 and bool(outputs[1].pcm))
        assert bytes(outputs[1].pcm[:400]) == source.pcm[paused * 4 : paused * 4 + 400]
        assert source.opens == 2


def test_seek_waits_for_native_read_and_keeps_latest_request(qtbot: QtBot) -> None:
    source = Source()
    source.block = True
    with player(qtbot) as (service, outputs):
        playlist = Playlist((region(0, 100000),), ("A",))
        service.play(source, playlist)
        qtbot.waitUntil(lambda: source.active == 1)
        service.seek(500)
        service.seek(800)
        qtbot.wait(50)
        assert source.opens == 1
        assert not outputs
        source.released.set()
        qtbot.waitUntil(lambda: bool(outputs) and bool(outputs[0].pcm))
        assert bytes(outputs[0].pcm[:400]) == source.pcm[3200:3600]
        assert source.opens == 2


def test_reader_failure_and_output_failure_release_everything(qtbot: QtBot) -> None:
    source = Source()
    with player(qtbot) as (service, outputs):
        errors: list[str] = []
        service.error.connect(errors.append)
        service.play(source, Playlist((region(0, 100000),), ("A",)))
        qtbot.waitUntil(lambda: bool(outputs) and bool(outputs[0].pcm))
        outputs[0].fail = True
        qtbot.waitUntil(lambda: not service.busy)
        assert service.state == PlaybackState.FAILED
        assert errors == ["Output disconnected"]
        assert source.active == 0
        assert service.source is None
        assert service.playlist is None
        source.fail = True
        service.play(source, Playlist((region(0, 100000),), ("A",)))
        qtbot.waitUntil(lambda: not service.busy)
        assert errors[-1] == "Disc changed"
        assert service.source is None
        assert service.playlist is None


def test_output_backpressure_is_bounded_and_cancellable(qtbot: QtBot) -> None:
    source = Source(200000)
    with player(qtbot) as (service, outputs):
        service.play(source, Playlist((region(0, 200000),), ("A",)))
        qtbot.waitUntil(lambda: bool(outputs))
        outputs[0].stalled = True
        qtbot.wait(50)
        assert source.active == 1
        service.stop()
        qtbot.waitUntil(lambda: not service.busy)
        assert source.active == 0
        assert outputs[0].closed


def test_device_open_failure_still_releases_the_reader(qtbot: QtBot) -> None:
    class BrokenOutput(Output):
        def open(self, device_id: str, volume: float) -> None:
            super().open(device_id, volume)
            raise ValueError("No usable output")

    with player(qtbot) as (service, _outputs):
        service._worker.factory = BrokenOutput
        source = Source(200000)
        errors = []
        service.error.connect(errors.append)
        service.play(source, Playlist((region(0, 200000),), ("A",)))
        qtbot.waitUntil(lambda: not service.busy)
        assert errors == ["No usable output"]
        assert source.active == 0


def test_underrun_waits_for_more_source_audio(qtbot: QtBot) -> None:
    release = Event()

    class DelayedSource:
        def stream(
            self,
            ranges: tuple[SampleRange, ...],
            cancel: CancellationToken,
            consume: Callable[[bytes], None],
        ) -> None:
            consume(b"abcd" * 12000)
            while not release.is_set():
                cancel.wait(0.01)
            consume(b"efgh" * 1000)

    with player(qtbot) as (service, outputs):
        service.play(DelayedSource(), Playlist((region(0, 13000),), ("A",)))
        qtbot.waitUntil(lambda: bool(outputs) and len(outputs[0].pcm) == 48000)
        qtbot.waitUntil(lambda: service.state == PlaybackState.BUFFERING)
        assert service.busy
        release.set()
        qtbot.waitUntil(lambda: not service.busy)
        assert bytes(outputs[0].pcm) == b"abcd" * 12000 + b"efgh" * 1000


def test_source_length_mismatch_is_not_success(qtbot: QtBot) -> None:
    class ShortSource:
        def stream(
            self,
            ranges: tuple[SampleRange, ...],
            cancel: CancellationToken,
            consume: Callable[[bytes], None],
        ) -> None:
            consume(bytes(20))

    with player(qtbot) as (service, _outputs):
        errors = []
        service.error.connect(errors.append)
        service.play(ShortSource(), Playlist((region(0, 200),), ("A",)))
        qtbot.waitUntil(lambda: not service.busy)
        assert service.state == PlaybackState.FAILED
        assert errors == ["Playback source ended before the requested range"]


def test_missing_native_output_reports_failure_without_hanging(qtbot: QtBot) -> None:
    service = PlaybackService()
    errors = []
    service.error.connect(errors.append)
    try:
        service.device_id = "deliberately-nonexistent-output"
        service.play(Source(), Playlist((region(0, 200),), ("A",)))
        qtbot.waitUntil(lambda: not service.busy, timeout=10000)
        assert service.state == PlaybackState.FAILED
        assert errors
    finally:
        qtbot.waitUntil(service.shutdown)
