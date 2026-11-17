"""Damaged test positions may move; accepted cache trials may not."""

from collections.abc import Callable
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.detection.cache import (
    detect_cache,
    validate_cache_rule,
)
from openaudiocopy.devices.hardware.detection.io import (
    InconclusiveDetection,
    Samples,
    UnreadableProbe,
)
from openaudiocopy.devices.hardware.detection.model import Outcome
from openaudiocopy.devices.hardware.detection.run import detect
from openaudiocopy.devices.hardware.interfaces import AudioTransfer

from ..fakes import full_toc, msf
from .fakes import DetectionBackend, DetectionConnection
from .test_speeds import RateBackend, RateConnection


class DamagedBackend(DetectionBackend):
    def __init__(self) -> None:
        super().__init__()
        self.fault: Callable[[int, int, bool], DeviceErrorCode | None] = (
            lambda _start, _count, _c2: None
        )
        self.attempts: list[tuple[int, int, bool]] = []
        self.failure_seconds = 0.01
        self.after_failure: Callable[[], None] = lambda: None

    def connect(self, identifier: str, cancel: CancellationToken) -> DamagedConnection:
        assert identifier == self.info.identifier
        cancel.check()
        connection = DamagedConnection(self)
        self.connections.append(connection)
        return connection


class DamagedConnection(DetectionConnection):
    def __init__(self, backend: DamagedBackend) -> None:
        super().__init__(backend)
        self.damaged = backend

    def read_audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
    ) -> AudioTransfer:
        backend = self.damaged
        backend.attempts.append((start, count, c2))
        failure = backend.fault(start, count, c2)
        if failure is not None:
            backend.elapsed += backend.failure_seconds
            backend.after_failure()
            raise DeviceError(failure, "Unreadable test audio")
        return super().read_audio(
            start, count, cancel, bypass_cache=bypass_cache, c2=c2
        )


class LargeAlbumBackend(DamagedBackend):
    def __init__(self, final_track_start: int) -> None:
        super().__init__()
        self.raw = b""
        tracks = tuple(
            (number, (number - 1) * final_track_start // 19, False)
            for number in range(1, 20)
        ) + ((20, final_track_start, False),)
        toc = bytearray(full_toc(tracks))
        toc[34:37] = msf(360000)
        self.snapshot = replace(self.snapshot, toc=bytes(toc))
        self.fault = lambda start, count, _c2: (
            DeviceErrorCode.READ_FAILED if start + count > final_track_start else None
        )

    def sector(self, position: int) -> bytes:
        if position in self.cache:
            self.cache.move_to_end(position)
            return self.cache[position]

        self.physical_reads[position] += 1
        data = b"".join(
            ((frame * 0x9E3779B9) & 0xFFFFFFFF).to_bytes(4, "little")
            for frame in range(position * 588, (position + 1) * 588)
        )
        self.cache[position] = data
        while len(self.cache) > self.capacity:
            self.cache.popitem(last=False)
        return data


@pytest.mark.parametrize(
    ("final_track_start", "selected_outer"),
    [(346000, 330000), (320000, 300000)],
)
def test_damaged_final_track_on_large_album_uses_other_outer_zone_audio(
    final_track_start: int, selected_outer: int
) -> None:
    backend = LargeAlbumBackend(final_track_start)
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)

    result = detect(drive, token, clock=backend.clock)

    assert result.c2_support.outcome == Outcome.YES
    assert result.cache.rule is not None
    assert result.c2_cache.rule is not None
    assert result.accurate_stream.outcome == Outcome.YES
    assert len(drive.layout.tracks) == 20
    assert drive.layout.lead_out == 360000
    for c2 in (False, True):
        assert backend.attempts.count((359995, 1, c2)) == 1
        assert backend.attempts.count((selected_outer, 1, c2)) > 9
    assert len(backend.cache) <= backend.capacity


def test_damaged_tail_does_not_prevent_complete_detection() -> None:
    backend = DamagedBackend()
    backend.fault = lambda start, count, _c2: (
        DeviceErrorCode.READ_FAILED if start + count > 4056 else None
    )
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)

    result = detect(drive, token, clock=backend.clock)

    assert result.c2_support.outcome == Outcome.YES
    assert result.cache.caching.outcome == Outcome.YES
    assert result.cache.rule is not None
    assert result.c2_cache.rule is not None
    assert result.accurate_stream.outcome == Outcome.YES
    assert backend.attempts.count((4091, 1, False)) == 1
    assert backend.attempts.count((4091, 1, True)) == 1
    assert backend.attempts.count((3754, 1, False)) > 9
    assert backend.attempts.count((3754, 1, True)) > 9
    assert all(connection.closed for connection in backend.connections)


def test_selected_targets_are_separate_per_format_and_scoped_to_one_run() -> None:
    backend = DamagedBackend()
    backend.fault = lambda start, _count, c2: (
        DeviceErrorCode.TIMEOUT if start == (4091 if c2 else 4) else None
    )
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)

    with drive.inspect(token, clock=backend.clock) as session:
        samples = Samples(
            session, token, drive.info.max_read_sectors, clock=backend.clock
        )
        assert samples.probe_targets() == (341, 2048, 4091)
        assert samples.probe_targets(c2=True) == (4, 2048, 3754)
        before = len(backend.attempts)
        assert samples.probe_targets() == (341, 2048, 4091)
        assert samples.probe_targets(c2=True) == (4, 2048, 3754)
        assert len(backend.attempts) == before

        backend.fault = lambda _start, _count, _c2: None
        another = Samples(
            session, token, drive.info.max_read_sectors, clock=backend.clock
        )
        assert another.probe_targets() == (4, 2048, 4091)


def test_unreadable_zone_does_not_authorize_cache_clearing() -> None:
    backend = DamagedBackend()
    backend.fault = lambda start, _count, _c2: (
        DeviceErrorCode.READ_FAILED if start >= 2730 else None
    )
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)

    result = detect(drive, token, clock=backend.clock)

    assert result.c2_support.outcome == Outcome.INCONCLUSIVE
    assert "zone 3" in result.c2_support.reason
    assert result.cache.rule is None
    assert result.c2_cache.rule is None
    for c2 in (False, True):
        failures = [
            start
            for start, _, requested_c2 in backend.attempts
            if requested_c2 == c2 and start >= 2730
        ]
        assert len(failures) <= 4
        assert len(failures) == len(set(failures))


def test_readable_targets_do_not_hide_unreadable_displacement_windows() -> None:
    backend = DamagedBackend()
    backend.fault = lambda start, count, _c2: (
        DeviceErrorCode.READ_FAILED if start < 200 and start + count > 5 else None
    )
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)

    result = detect(drive, token, clock=backend.clock)

    assert result.c2_support.outcome == Outcome.YES
    assert result.cache.rule is None
    assert result.c2_cache.rule is None
    assert not any(start == 341 for start, _, _ in backend.attempts)


@pytest.mark.parametrize(
    "code",
    [
        DeviceErrorCode.INVALID_RESPONSE,
        DeviceErrorCode.MEDIA_CHANGED,
        DeviceErrorCode.UNSUPPORTED,
        DeviceErrorCode.BUSY,
    ],
)
def test_target_selection_does_not_hide_non_read_failures(
    code: DeviceErrorCode,
) -> None:
    backend = DamagedBackend()
    backend.fault = lambda _start, _count, _c2: code
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    with drive.inspect(token, clock=backend.clock) as session:
        samples = Samples(
            session, token, drive.info.max_read_sectors, clock=backend.clock
        )
        with pytest.raises(DeviceError) as caught:
            samples.probe_targets()
        assert caught.value.code == code
    assert len(backend.attempts) == 1


def test_target_selection_does_not_turn_budget_expiry_into_another_probe() -> None:
    backend = DamagedBackend()
    backend.failure_seconds = 2
    backend.fault = lambda _start, _count, _c2: DeviceErrorCode.READ_FAILED
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    with drive.inspect(token, clock=backend.clock) as session:
        samples = Samples(
            session, token, drive.info.max_read_sectors, clock=backend.clock
        )
        samples.begin("Test selection", seconds=1)
        with pytest.raises(InconclusiveDetection, match="budget") as caught:
            samples.probe_targets()
        assert not isinstance(caught.value, UnreadableProbe)
    assert len(backend.attempts) == 1


def test_target_selection_stops_after_cancelled_failed_read() -> None:
    backend = DamagedBackend()
    backend.fault = lambda _start, _count, _c2: DeviceErrorCode.READ_FAILED
    token = CancellationToken()
    backend.after_failure = token.cancel
    drive = HardwareService(backend).load(backend.info.identifier, token)
    with drive.inspect(token, clock=backend.clock) as session:
        samples = Samples(
            session, token, drive.info.max_read_sectors, clock=backend.clock
        )
        with pytest.raises(JobCancelled):
            samples.probe_targets()
    assert len(backend.attempts) == 1


def test_final_validation_never_substitutes_another_readable_position() -> None:
    backend = DamagedBackend()
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    with drive.inspect(token, clock=backend.clock) as session:
        samples = Samples(
            session, token, drive.info.max_read_sectors, clock=backend.clock
        )
        result = detect_cache(samples)
        assert result.rule is not None
        backend.fault = lambda start, _count, _c2: (
            DeviceErrorCode.READ_FAILED if start == 4091 else None
        )
        before = len(backend.attempts)
        with pytest.raises(UnreadableProbe):
            validate_cache_rule(samples, result.rule)
        assert samples.probe_targets() == (4, 2048, 4091)
        assert (3754, 1, False) not in backend.attempts[before:]


@pytest.mark.parametrize(("damaged_edges", "comparisons"), [(False, 36), (True, 54)])
def test_timing_comparison_counts_include_each_tested_direction(
    damaged_edges: bool, comparisons: int
) -> None:
    backend = DamagedBackend()
    if damaged_edges:
        backend.fault = lambda start, _count, _c2: (
            DeviceErrorCode.READ_FAILED if start in (4, 4091) else None
        )
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)

    with drive.inspect(token, clock=backend.clock) as session:
        samples = Samples(
            session, token, drive.info.max_read_sectors, clock=backend.clock
        )
        result = detect_cache(samples)
        assert result.rule is not None
        assert result.caching.observations == comparisons
        assert validate_cache_rule(samples, result.rule) == comparisons


def test_all_speeds_reuse_the_same_selected_targets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = RateBackend()
    attempts: list[tuple[int, int, bool, int]] = []
    original_read = RateConnection.read_audio

    def read(
        self: RateConnection,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
    ) -> AudioTransfer:
        attempts.append((start, count, c2, self.rates.rate))
        if start == 4091:
            raise DeviceError(DeviceErrorCode.READ_FAILED, "Damaged outer probe")
        return original_read(
            self, start, count, cancel, bypass_cache=bypass_cache, c2=c2
        )

    monkeypatch.setattr(RateConnection, "read_audio", read)
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    result = detect(drive, token, clock=backend.clock)

    assert result.cache.rule is not None
    assert result.c2_cache.rule is not None
    assert result.cache.rule.tested_speeds == (None, 704, 1408, 4224)
    assert result.c2_cache.rule.tested_speeds == (None, 704, 1408, 4224)
    assert sum(start == 4091 for start, _, _, _ in attempts) == 2
    for c2 in (False, True):
        for rate in (704, 1408, 4224):
            assert (3754, 1, c2, rate) in attempts
