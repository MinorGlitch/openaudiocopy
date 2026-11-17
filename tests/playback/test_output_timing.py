"""Audio refill and current positions must not wait for GUI event delivery."""

import time
from collections.abc import Callable
from types import SimpleNamespace

import pytest
from pytestqt.qtbot import QtBot

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.playback.buffer import PcmBuffer
from openaudiocopy.core.playback.model import PlaybackState, Playlist
from openaudiocopy.playback.output_status import LatestOutputStatus, OutputStatus
from openaudiocopy.playback.output_worker import OutputRun, OutputWorker
from openaudiocopy.playback.service import PlaybackService

from .test_playback import Source, region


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
