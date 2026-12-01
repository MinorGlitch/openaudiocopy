"""Scripted audio outputs and sources for playback tests."""

import struct
import time
import wave
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import Event, get_ident

from pytestqt.qtbot import QtBot

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.playback.service import PlaybackService


class ClockSink:
    """Consume queued PCM by a clock; starvation never counts as played frames."""

    def __init__(self, clock: Callable[[], float]) -> None:
        self.clock = clock
        self.owner = 0
        self.accepted = bytearray()
        self.consumed = 0
        self.last = clock()
        self.fraction = 0.0
        self.closed = False
        self.starvations = 0
        self.maximum_write = 20000
        self.reported_position = 0
        self.position_time = self.last
        self.close_time = self.last

    def _advance(self) -> None:
        assert self.owner == get_ident()
        now = self.clock()
        exact = (now - self.last) * 44100 + self.fraction
        elapsed = int(exact)
        self.last = now
        self.fraction = exact - elapsed
        available = len(self.accepted) // 4 - self.consumed
        self.consumed += min(available, elapsed)
        if available and elapsed > available:
            self.starvations += 1

    def open(self, device_id: str, volume: float) -> None:
        self.owner = get_ident()
        self.last = self.clock()

    def write(self, pcm: bytes) -> int:
        self._advance()
        free = 22050 - (len(self.accepted) // 4 - self.consumed)
        count = min(len(pcm), free * 4, self.maximum_write)
        self.accepted.extend(pcm[:count])
        return count

    def position(self) -> int:
        self._advance()
        self.reported_position = self.consumed
        self.position_time = self.last
        return self.consumed

    def drained(self) -> bool:
        self._advance()
        return self.consumed == len(self.accepted) // 4

    def volume(self, value: float) -> None:
        assert self.owner == get_ident()

    def close(self) -> None:
        self._advance()
        self.close_time = self.last
        self.closed = True


class ClockedOutput:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self.capacity = 22050
        self.pcm = bytearray()
        self.consumed = 0
        self.updated = clock()
        self.started = False
        self.closed = False
        self.underruns = 0

    def _advance(self) -> None:
        now = self.clock()
        available = len(self.pcm) // 4 - self.consumed
        if not self.started or not available:
            self.updated = now
            return
        requested = int((now - self.updated) * 44100)
        taken = min(requested, available)
        self.consumed += taken
        self.updated += taken / 44100
        if requested > available:
            self.underruns += 1
            self.updated = now

    def open(self, device_id: str, volume: float) -> None:
        self.updated = self.clock()

    def write(self, pcm: bytes) -> int:
        self._advance()
        free = self.capacity - (len(self.pcm) // 4 - self.consumed)
        count = min(len(pcm), free * 4)
        self.pcm.extend(pcm[:count])
        self.started |= bool(count)
        return count

    def position(self) -> int:
        self._advance()
        return self.consumed

    def drained(self) -> bool:
        self._advance()
        return self.consumed == len(self.pcm) // 4

    def volume(self, value: float) -> None:
        pass

    def close(self) -> None:
        self.closed = True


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


def wave_file(path: Path) -> bytes:
    pcm = b"".join(struct.pack("<hh", i, -i) for i in range(10000))
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(2)
        audio.setsampwidth(2)
        audio.setframerate(44100)
        audio.writeframes(pcm)
    return pcm
