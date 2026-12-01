"""Audio refill and current positions must not wait for GUI event delivery."""

import math
import struct
import time
from collections.abc import Callable
from types import SimpleNamespace

import pytest
from pytestqt.qtbot import QtBot
from support.playback import ClockedOutput, ClockSink, Source, region

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.playback.buffer import PcmBuffer
from openaudiocopy.core.playback.model import PlaybackState, Playlist
from openaudiocopy.playback.output_status import LatestOutputStatus, OutputStatus
from openaudiocopy.playback.output_worker import OutputRun, OutputWorker
from openaudiocopy.playback.service import PlaybackService


def test_refill_fills_sink_and_survives_delayed_pumps(qtbot: QtBot) -> None:
    now = [0.0]
    output = ClockedOutput(lambda: now[0])
    buffer = PcmBuffer()
    original = b"abcd" * 44100
    buffer.put(original, CancellationToken())
    buffer.finish()
    run = OutputRun(
        generation=1,
        buffer=buffer,
        cancel=CancellationToken(),
        device_id="",
        volume=0.0,
        frames=44100,
        status=LatestOutputStatus(),
    )
    worker = OutputWorker(lambda: output)
    try:
        worker.start(run)
        assert len(output.pcm) // 4 == output.capacity
        for _ in range(2):
            now[0] += 0.2
            worker.pump()
            assert len(output.pcm) // 4 - output.consumed == output.capacity
        assert output.underruns == 0
        assert bytes(output.pcm) == original[: len(output.pcm)]
    finally:
        if worker.run is not None:
            worker.finish("")


def test_short_sources_finish_prebuffer_without_waiting_for_more(qtbot: QtBot) -> None:
    output = ClockedOutput(lambda: 0.0)
    buffer = PcmBuffer()
    token = CancellationToken()
    run = OutputRun(
        generation=1,
        buffer=buffer,
        cancel=token,
        device_id="",
        volume=0.0,
        frames=200,
        status=LatestOutputStatus(),
    )
    worker = OutputWorker(lambda: output)
    try:
        buffer.put(b"abcd" * 100, token)
        worker.start(run)
        assert worker.output is None
        assert run.status.read().buffering
        buffer.put(b"efgh" * 100, token)
        buffer.finish()
        worker.pump()
        assert bytes(output.pcm) == b"abcd" * 100 + b"efgh" * 100
    finally:
        if worker.run is not None:
            worker.finish("")


def test_status_interpolation_stops_at_submitted_audio_and_buffering() -> None:
    playing = OutputStatus(4410, 8820, False, 10.0, display_frame=4410)
    assert playing.position(10.05) == pytest.approx(6615, abs=1)
    assert playing.position(11.0) == 8820
    waiting = OutputStatus(4410, 8820, True, 10.0)
    assert waiting.position(11.0) == 4410


def test_unchanged_native_counter_does_not_restart_the_display_clock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [10.0]
    monkeypatch.setattr(
        "openaudiocopy.playback.output_status.time.monotonic", lambda: now[0]
    )
    status = LatestOutputStatus()
    status.update(0, 22050, False)
    now[0] += 0.01
    status.update(0, 22050, False)
    assert status.read().position(now[0]) == pytest.approx(441, abs=1)


def test_coarse_native_counter_never_rewinds_playhead_and_starvation_freezes_it(
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [10.0]
    clock = SimpleNamespace(monotonic=lambda: now[0])
    monkeypatch.setattr("openaudiocopy.playback.output_status.time", clock)
    monkeypatch.setattr("openaudiocopy.playback.service.time", clock)
    service = PlaybackService()
    service.playlist = Playlist((region(0, 88200),), ("A",))
    service._output_done = False
    positions = []
    try:
        # The display runs at 60 Hz; the native counter reports 512-frame
        # periods. A new counter value can trail the previous interpolation.
        for tick in range(1, 61):
            now[0] = 10.0 + tick / 60
            consumed = (tick * 735 // 512) * 512
            service._status.update(consumed, 66150, False)
            positions.append(service.current_position())
            now[0] += 0.008
            positions.append(service.current_position())

        assert positions == sorted(positions)
        assert positions[-1] < 66150
        service._status.update(66150, 66150, True)
        assert service.current_position() == 66150
        now[0] += 5.0
        assert service.current_position() == 66150

        service._status.update(66150, 88200, False)
        assert service.current_position() == 66150
        now[0] += 0.1
        assert service.current_position() == pytest.approx(70560, abs=1)
    finally:
        service._output_done = True
        assert service.shutdown()


def test_blocked_gui_does_not_stop_output_or_queue_old_positions(qtbot: QtBot) -> None:
    output = ClockedOutput()
    source = Source(4 * 44100)
    service = PlaybackService(output_factory=lambda: output)
    changes = []
    positions = []
    service.changed.connect(lambda: changes.append(service.state))
    service.position_changed.connect(lambda: positions.append(service.position))
    try:
        service.play(source, Playlist((region(0, len(source.pcm) // 4),), ("A",)))
        qtbot.waitUntil(lambda: service.state == PlaybackState.PLAYING)
        before = service.current_position()
        changed_before = len(changes)
        positions_before = len(positions)
        time.sleep(0.25)  # Deliberately do not dispatch GUI events.
        after = service.current_position()
        assert after - before >= int(0.20 * 44100)
        assert len(positions) == positions_before
        assert output.underruns == 0
        qtbot.wait(40)
        assert len(positions) - positions_before <= 3
        assert len(changes) == changed_before
        assert positions[-1] >= after
        assert bytes(output.pcm) == source.pcm[: len(output.pcm)]
    finally:
        service.stop()
        qtbot.waitUntil(lambda: not service.busy)
        qtbot.waitUntil(service.shutdown)


def _region(first: int, end: int) -> SampleRange:
    return SampleRange(SampleFramePosition(first), SampleFramePosition(end))


def test_rebuffer_after_source_gap_preserves_pcm_and_freezes_position(
    qtbot: QtBot,
) -> None:
    clock = [0.0]
    output = ClockSink(lambda: clock[0])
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
    outputs: list[ClockSink] = []

    def factory() -> ClockSink:
        sink = ClockSink(time.monotonic)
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
