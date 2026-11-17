"""Independent checks of buffered output and transport operations during GUI stalls."""

import math
import struct
import time
from collections.abc import Callable
from threading import get_ident

from pytestqt.qtbot import QtBot

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.playback.buffer import PcmBuffer
from openaudiocopy.core.playback.model import PlaybackState, Playlist
from openaudiocopy.playback.output_status import LatestOutputStatus
from openaudiocopy.playback.output_worker import OutputRun, OutputWorker
from openaudiocopy.playback.service import PlaybackService


def _region(first: int, end: int) -> SampleRange:
    return SampleRange(SampleFramePosition(first), SampleFramePosition(end))


class _ClockSink:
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


def test_rebuffer_after_source_gap_preserves_pcm_and_freezes_position(
    qtbot: QtBot,
) -> None:
    clock = [0.0]
    output = _ClockSink(lambda: clock[0])
    token = CancellationToken()
    buffer = PcmBuffer()
    status = LatestOutputStatus()
    pcm = b"".join(struct.pack("<hh", n % 31000, -(n % 31000)) for n in range(44100))
    buffer.put(pcm[: 12000 * 4], token)
    worker = OutputWorker(lambda: output)
    run = OutputRun(1, buffer, token, "", 0.0, 44100, status)
    try:
        worker.start(run)
        assert len(output.accepted) == 12000 * 4
        clock[0] = 0.30
        worker.pump()
        waiting = status.read()
        assert waiting.buffering and waiting.frames == 12000
        assert waiting.position(waiting.recorded_at + 60) == 12000

        buffer.put(pcm[12000 * 4 : 16000 * 4], token)
        worker.pump()
        assert len(output.accepted) == 12000 * 4
        buffer.put(pcm[16000 * 4 :], token)
        buffer.finish()
        clock[0] = 0.50
        worker.pump()
        assert not status.read().buffering
        for _ in range(120):
            if worker.run is None:
                break
            clock[0] += 0.01
            worker.pump()
        assert worker.run is None
        assert bytes(output.accepted) == pcm
        assert output.consumed == 44100
        assert output.closed
    finally:
        if worker.run is not None:
            worker.finish("")


class _Producer:
    def __init__(self) -> None:
        self.pcm = b"".join(
            struct.pack("<hh", n % 31000, -(n % 31000)) for n in range(200000)
        )
        self.active = 0
        self.starts: list[int] = []

    def stream(
        self,
        ranges: tuple[SampleRange, ...],
        cancel: CancellationToken,
        consume: Callable[[bytes], None],
    ) -> None:
        assert self.active == 0
        self.active += 1
        self.starts.append(ranges[0].start)
        try:
            for region in ranges:
                for first in range(region.start, region.end, 1024):
                    cancel.wait(0.0005)
                    consume(self.pcm[first * 4 : min(first + 1024, region.end) * 4])
        finally:
            self.active -= 1


def test_gui_stall_then_pause_resume_and_seek_use_consumed_audio(qtbot: QtBot) -> None:
    source = _Producer()
    outputs: list[_ClockSink] = []

    def factory() -> _ClockSink:
        sink = _ClockSink(time.monotonic)
        outputs.append(sink)
        return sink

    service = PlaybackService(output_factory=factory)
    state_events: list[PlaybackState] = []
    position_events: list[int] = []
    service.changed.connect(lambda: state_events.append(service.state))
    service.position_changed.connect(lambda: position_events.append(service.position))
    try:
        service.play(source, Playlist((_region(0, 200000),), ("Track",)))
        qtbot.waitUntil(lambda: service.state == PlaybackState.PLAYING)
        first_position = service.position
        before_states = len(state_events)
        before_positions = len(position_events)
        until = time.monotonic() + 0.15
        while time.monotonic() < until:
            # Keep the GUI occupied with Python work, rather than a sleeping GUI.
            sum(index * index for index in range(4000))
        assert len(state_events) == before_states
        assert len(position_events) == before_positions
        assert service.position - first_position >= 4000
        assert outputs[0].starvations == 0

        service.pause()
        qtbot.waitUntil(lambda: service.state == PlaybackState.PAUSED)
        paused = service.position
        assert paused == outputs[0].reported_position
        # position() and close() are distinct calls. The simulated device may
        # consume more frames between them; resume must use the actual report,
        # and any extra consumption must fit that measured clock interval.
        query_to_close = outputs[0].close_time - outputs[0].position_time
        assert 0 <= outputs[0].consumed - paused <= math.ceil(query_to_close * 44100)
        assert outputs[0].closed and source.active == 0
        service.pause()
        qtbot.waitUntil(lambda: len(outputs) == 2 and bool(outputs[1].accepted))
        assert source.starts[1] == paused
        assert outputs[1].accepted[:400] == source.pcm[paused * 4 : paused * 4 + 400]

        service.seek(50000)
        service.seek(70000)
        qtbot.waitUntil(lambda: len(outputs) == 3 and bool(outputs[2].accepted))
        assert source.starts[-1] == 70000
        assert outputs[1].closed
        assert outputs[2].accepted[:400] == source.pcm[280000:280400]
        assert service.position >= 70000
    finally:
        service.stop()
        qtbot.waitUntil(lambda: not service.busy)
        qtbot.waitUntil(service.shutdown)
