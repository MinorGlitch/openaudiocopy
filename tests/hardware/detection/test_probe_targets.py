"""Damaged test positions may move; accepted cache trials may not."""

from collections.abc import Callable
from dataclasses import replace

import pytest
from support.detection import BufferedBackend
from support.scripted_drive import DetectionBackend, DetectionConnection, full_toc, msf

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.detection.cache import detect_cache
from openaudiocopy.devices.hardware.detection.io import (
    InconclusiveDetection,
    Samples,
    UnreadableProbe,
)
from openaudiocopy.devices.hardware.detection.model import (
    DriveOptions,
    DriveRecord,
    Outcome,
)
from openaudiocopy.devices.hardware.detection.run import detect
from openaudiocopy.devices.hardware.detection.strategy import configure
from openaudiocopy.devices.hardware.interfaces import AudioTransfer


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
    ("final_track_start", "selected_outer", "rejected"),
    [(346000, 330000, 1), (320000, 300000, 2)],
)
def test_damaged_final_track_on_large_album_uses_other_outer_zone_audio(
    final_track_start: int, selected_outer: int, rejected: int
) -> None:
    backend = LargeAlbumBackend(final_track_start)
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)

    result = detect(drive, token, clock=backend.clock)

    assert result.c2_support.outcome == Outcome.YES
    assert result.cache.rule is not None
    assert result.accurate_stream.outcome == Outcome.YES
    assert len(drive.layout.tracks) == 20
    assert drive.layout.lead_out == 360000
    # Each position in the damaged track is given up at the first failed read
    # of its surroundings, once for both formats. C2 pointers are read along.
    failed = [
        (start, count, c2)
        for start, count, c2 in backend.attempts
        if start + count > final_track_start
    ]
    assert len(failed) == rejected
    assert all(c2 for _, _, c2 in failed)
    # The cache test times its reads there; the C2 test reads it once.
    assert backend.attempts.count((selected_outer, 1, False)) > 9
    assert backend.attempts.count((selected_outer, 1, True)) >= 1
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
    assert result.accurate_stream.outcome == Outcome.YES
    # The surroundings of 4091 and of 3754 reach into the damaged tail.
    failed = [attempt for attempt in backend.attempts if sum(attempt[:2]) > 4056]
    assert failed == [(4051, 8, True), (4050, 8, True)]
    assert backend.attempts.count((3413, 1, False)) > 9
    assert backend.attempts.count((3413, 1, True)) >= 1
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
        # The surroundings of 4091 are read with C2 pointers, which fails,
        # and are then unreadable for both formats.
        assert samples.probe_targets() == (341, 2048, 3754)
        assert samples.probe_targets(c2=True) == (4, 2048, 3754)
        before = len(backend.attempts)
        assert samples.probe_targets() == (341, 2048, 3754)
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
    for c2 in (False, True):
        failures = [
            start
            for start, _, requested_c2 in backend.attempts
            if requested_c2 == c2 and start >= 2730
        ]
        assert len(failures) <= 4
        assert len(failures) == len(set(failures))


def test_a_position_with_unreadable_surroundings_is_replaced() -> None:
    backend = DamagedBackend()
    backend.fault = lambda start, count, _c2: (
        DeviceErrorCode.READ_FAILED if start < 200 and start + count > 5 else None
    )
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)

    with drive.inspect(token, clock=backend.clock) as session:
        samples = Samples(
            session, token, drive.info.max_read_sectors, clock=backend.clock
        )
        # Sector 4 itself reads, but the reads that clear the cache around it
        # would not. 341 and 682 lie within reach of the damage as well.
        assert samples.probe_targets() == (1023, 2048, 4091)
        assert samples.probe_targets(c2=True) == (1023, 2048, 4091)
        # Only the read that shows whether C2 pointers arrive touches sector 4.
        single_reads = [attempt for attempt in backend.attempts if attempt[1] == 1]
        assert [attempt for attempt in single_reads if attempt[0] < 1023] == [
            (4, 1, True)
        ]

        result = detect_cache(samples)
        assert result.rule is not None


def test_surroundings_are_read_in_commands_the_transport_delivers() -> None:
    backend = DamagedBackend()
    backend.fault = lambda _start, count, _c2: (
        DeviceErrorCode.READ_FAILED if count > 3 else None
    )
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)

    with drive.inspect(token, clock=backend.clock) as session:
        samples = Samples(
            session, token, drive.info.max_read_sectors, clock=backend.clock
        )
        assert samples.probe_targets() == (4, 2048, 4091)

    # After the single sector that shows C2 pointers arrive, the advertised
    # size and its half are refused once; a quarter is delivered.
    assert [count for _, count, _ in backend.attempts[:4]] == [1, 8, 4, 2]
    assert max(count for _, count, _ in backend.attempts[3:]) == 2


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
    # The first read asks one sector for C2 pointers. A drive that rejects
    # those is read without them, and a refused transfer length is retried
    # smaller, down to one sector.
    attempted_sizes = [1]
    if code == DeviceErrorCode.UNSUPPORTED:
        attempted_sizes = [1, 8, 4, 2, 1]
    assert [count for _, count, _ in backend.attempts] == attempted_sizes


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
        again = detect_cache(samples)
        assert again.rule is None
        assert again.caching.reason == "Unreadable test audio"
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


def flag_c2(monkeypatch: pytest.MonkeyPatch, flagged: Callable[[int], bool]) -> None:
    """Set a C2 pointer in every sector the predicate names."""
    original = DamagedConnection.read_audio

    def read(
        self: DamagedConnection,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
    ) -> AudioTransfer:
        transfer = original(
            self, start, count, cancel, bypass_cache=bypass_cache, c2=c2
        )
        if not c2:
            return transfer

        sectors = bytearray(transfer.data)
        for index in range(count):
            if flagged(start + index):
                sectors[index * 2646 + 2352] = 0x80
        return AudioTransfer(bytes(sectors), c2_pointers=True)

    monkeypatch.setattr(DamagedConnection, "read_audio", read)


def test_a_position_with_c2_errors_around_it_is_passed_over(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A failing passage can read without an error once and fail the next
    # time. Its C2 errors show it while the positions are chosen.
    flag_c2(monkeypatch, lambda sector: sector >= 3900)
    backend = DamagedBackend()
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)

    with drive.inspect(token, clock=backend.clock) as session:
        samples = Samples(
            session, token, drive.info.max_read_sectors, clock=backend.clock
        )
        # 4091, 3754 and 3413 lie within 640 sectors of the flagged audio.
        assert samples.probe_targets() == (4, 2048, 3071)
        assert samples.probe_targets(c2=True) == (4, 2048, 3071)


def test_c2_pointers_set_everywhere_do_not_prevent_selection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    flag_c2(monkeypatch, lambda _sector: True)
    backend = DamagedBackend()
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)

    with drive.inspect(token, clock=backend.clock) as session:
        samples = Samples(
            session, token, drive.info.max_read_sectors, clock=backend.clock
        )
        assert samples.probe_targets() == (4, 2048, 4091)


def test_surroundings_are_read_without_c2_on_a_drive_that_rejects_it() -> None:
    backend = DamagedBackend()
    backend.c2_supported = False
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)

    with drive.inspect(token, clock=backend.clock) as session:
        samples = Samples(
            session, token, drive.info.max_read_sectors, clock=backend.clock
        )
        assert samples.probe_targets() == (4, 2048, 4091)

    assert [c2 for _, _, c2 in backend.attempts].count(True) == 1


@pytest.mark.parametrize("prefetch", [64, 96])
@pytest.mark.parametrize("c2", [False, True])
def test_inward_probe_targets_do_not_authorize_stale_backward_displacement(
    prefetch: int, c2: bool
) -> None:
    backend = BufferedBackend(prefetch)
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    result = detect(drive, token, clock=backend.clock)
    cache = result.cache
    assert cache.rule is not None

    options = DriveOptions(use_c2=c2)
    configured = configure(drive, DriveRecord(result, options))
    backend.cache.clear()
    backend.physical_reads.clear()
    backend.log.clear()
    backend.corrupt_first.add(1000)
    expected = backend.raw[1000 * 2352 : 1064 * 2352]

    with configured.open(configured.layout.media_id) as session:
        original = session.read(SectorAddress(1000), SectorCount(64), token, c2=c2)
        assert original.pcm != expected
        before = backend.physical_reads[1000]
        corrected = session.read(
            SectorAddress(1000),
            SectorCount(64),
            token,
            bypass_cache=True,
            c2=c2,
        )

    assert corrected.fresh
    assert backend.physical_reads[1000] > before
    assert corrected.pcm == expected
    assert cache.rule.read_ahead_sectors >= prefetch
    assert len(backend.cache) <= 64 + prefetch
    assert all(connection.closed for connection in backend.connections)
