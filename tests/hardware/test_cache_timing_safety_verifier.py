"""Independent execution checks for cache timing without timing-based freshness."""

import random
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import (
    CachePreparationError,
    DeviceError,
    ReadBlock,
)
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, TrackKind
from openaudiocopy.core.models.drive_speed import DriveSpeed
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.cache import (
    CachePlanner,
    CacheReadTiming,
    SectorRead,
)
from openaudiocopy.devices.hardware.capabilities import CacheMethod, CacheRule
from openaudiocopy.devices.hardware.session import HardwareSession

from .cache_fakes import CachedBackend, CachedConnection


def read_target(session: HardwareSession, token: CancellationToken) -> ReadBlock:
    return session.read(SectorAddress(20), SectorCount(1), token, bypass_cache=True)


@pytest.mark.parametrize("failure", ["short", "read", "cancel", "media"])
def test_incomplete_clearing_does_not_publish_prefix_timing(failure: str) -> None:
    backend = CachedBackend(capacity=8)
    token = CancellationToken()
    rule = replace(backend.cache_rule(), eviction_sectors=SectorCount(16))
    drive = HardwareService(backend).load(backend.info.identifier, token)
    drive = drive.with_cache_rule(rule)
    elapsed = 0.0

    def after_read() -> None:
        nonlocal elapsed
        elapsed += 1.0
        if len(backend.log) != 2:
            return
        if failure == "cancel":
            token.cancel()
        elif failure == "media":
            backend.snapshot = replace(backend.snapshot, generation="changed")

    backend.after_read = after_read
    if failure == "short":
        backend.short_at = 2
    elif failure == "read":
        backend.fail_at = 2
    with drive.open(drive.layout.media_id) as session:
        assert isinstance(session, HardwareSession)
        session._clock = lambda: elapsed
        planner = session._cache_planner

        if failure in ("cancel", "media"):
            with pytest.raises(JobCancelled if failure == "cancel" else DeviceError):
                read_target(session, token)
            assert len(backend.log) == 2
            assert planner.readable_ranges == ()
            assert planner._costs == ()
            assert planner._entry_seconds is None
            assert backend.physical_reads[20] == 0
            return

        # The second packet of the window before the target fails. The same
        # acquisition reads the sixteen sectors after the target instead, in
        # two packets of one second each.
        block = read_target(session, token)
        assert backend.log[:4] == [(4, 8), (12, 8), (21, 8), (29, 8)]
        assert len(backend.log) == 5

        window = SectorRead(SectorAddress(21), SectorCount(16))
        prefix = SectorRead(SectorAddress(4), SectorCount(8))
        assert planner.readable_ranges == (window,)
        assert planner.estimated_seconds(window) == 2.0
        assert planner.estimated_seconds(prefix) is None
        assert planner._entry_seconds == 1.0
        assert block.fresh and block.acquisition_id == 1
        assert backend.physical_reads[20] == 1


def test_three_incomplete_windows_publish_no_timing_and_deliver_nothing() -> None:
    backend = CachedBackend(capacity=8)
    backend.unreadable.update((13, 25))
    token = CancellationToken()
    rule = replace(backend.cache_rule(), eviction_sectors=SectorCount(16))
    drive = HardwareService(backend).load(backend.info.identifier, token)
    drive = drive.with_cache_rule(rule)
    elapsed = 0.0

    def after_read() -> None:
        nonlocal elapsed
        elapsed += 1.0

    backend.after_read = after_read
    with drive.open(drive.layout.media_id) as session:
        assert isinstance(session, HardwareSession)
        session._clock = lambda: elapsed
        planner = session._cache_planner

        with pytest.raises(CachePreparationError) as failure:
            read_target(session, token)

        # The window before the target fails in its second packet, the window
        # after it in its first, and the window before it again in its third
        # four-sector packet. Three packets succeeded; none of them counts.
        assert backend.log == [
            (4, 8),
            (12, 8),
            (21, 8),
            (4, 4),
            (8, 4),
            (12, 4),
        ]
        assert (failure.value.start, failure.value.count) == (12, 4)
        assert planner.readable_ranges == ()
        assert planner._costs == ()
        assert planner._entry_seconds is None
        assert backend.physical_reads[20] == 0


@pytest.mark.parametrize("target_fails", [False, True])
def test_only_full_clearing_time_is_recorded_even_when_target_fails(
    target_fails: bool,
) -> None:
    backend = CachedBackend(capacity=8)
    token = CancellationToken()
    rule = replace(backend.cache_rule(), eviction_sectors=SectorCount(16))
    drive = HardwareService(backend).load(backend.info.identifier, token)
    drive = drive.with_cache_rule(rule)
    elapsed = 0.0

    def after_read() -> None:
        nonlocal elapsed
        elapsed += 10.0 if backend.log[-1][1] == 1 else 0.25

    backend.after_read = after_read
    if target_fails:
        backend.fail_at = 3
    with drive.open(drive.layout.media_id) as session:
        assert isinstance(session, HardwareSession)
        session._clock = lambda: elapsed
        if target_fails:
            with pytest.raises(DeviceError):
                read_target(session, token)
        else:
            block = read_target(session, token)
            assert block.fresh and block.acquisition_id == 1
            assert (
                block.pcm
                == backend.raw[block.start * 2352 : block.start * 2352 + len(block.pcm)]
            )
        first = backend.log[0][0]
        window = SectorRead(SectorAddress(first), SectorCount(16))
        assert session._cache_planner.estimated_seconds(window) == 0.5
        assert (
            session._cache_planner.estimated_seconds(
                SectorRead(SectorAddress(20), SectorCount(1))
            )
            is None
        )
        assert session._cache_planner.readable_ranges == (window,)


class SpeedBackend(CachedBackend):
    def __init__(self) -> None:
        super().__init__(capacity=8)
        self.rate = 1408

    def connect(self, identifier: str, cancel: CancellationToken) -> SpeedConnection:
        assert identifier == self.info.identifier
        cancel.check()
        connection = SpeedConnection(self)
        self.connections.append(connection)
        return connection


class SpeedConnection(CachedConnection):
    def __init__(self, backend: SpeedBackend) -> None:
        super().__init__(backend)
        self.speed_backend = backend

    def read_speed(self, cancel: CancellationToken) -> DriveSpeed:
        cancel.check()
        return DriveSpeed(current_kbps=self.speed_backend.rate, maximum_kbps=1408)

    def set_read_speed(self, kbps: int | None, cancel: CancellationToken) -> None:
        cancel.check()
        self.speed_backend.rate = 1408 if kbps is None else kbps


def test_real_session_speed_change_drops_timing_but_preserves_readable_ranges() -> None:
    backend = SpeedBackend()
    token = CancellationToken()
    rule = replace(
        backend.cache_rule(),
        eviction_sectors=SectorCount(16),
    )
    drive = HardwareService(backend).load(backend.info.identifier, token)
    drive = drive.with_cache_rule(rule)
    with drive.open(drive.layout.media_id) as session:
        assert isinstance(session, HardwareSession)
        read_target(session, token)
        ranges = session._cache_planner.readable_ranges
        assert ranges
        assert session._cache_planner.estimated_seconds(ranges[0]) is not None
        session.set_read_speed(704, token)
        assert backend.rate == 704
        assert session._cache_planner.readable_ranges == ranges
        assert session._cache_planner.estimated_seconds(ranges[0]) is None
        assert session._cache_planner._entry_seconds is None
        assert session._cache_planner._costs == ()


def test_timing_relocation_rechecks_mixed_mode_audio_regions() -> None:
    layout = DiscLayout(
        "timed-mixed-mode",
        (
            DiscTrack(1, SectorAddress(0), SectorAddress(512)),
            DiscTrack(2, SectorAddress(512), SectorAddress(1024), TrackKind.DATA),
            DiscTrack(3, SectorAddress(1024), SectorAddress(1536)),
        ),
        SectorAddress(1536),
    )
    planner = CachePlanner()
    # The window that ends before the target is slow. The fastest measured
    # sectors lie in the data track; the fastest measured audio follows the target.
    for start, seconds in ((900, 0.001), (1028, 10.0), (1300, 0.1)):
        window = SectorRead(SectorAddress(start), SectorCount(64))
        planner.completed(window, (CacheReadTiming(window, seconds),))
    plan = planner.plan(
        layout,
        SectorRead(SectorAddress(1100), SectorCount(64)),
        CacheRule(CacheMethod.DISPLACE, SectorCount(64), SectorCount(8)),
        SectorCount(8),
    )
    assert plan.window == SectorRead(SectorAddress(1300), SectorCount(64))
    assert plan.estimated_seconds == pytest.approx(0.1)
    assert len(plan.reads) == 8
    assert all(read.start >= 1172 and read.end <= 1536 for read in plan.reads)


def test_bounded_cost_coarsening_never_underestimates_latest_sector_timings() -> None:
    planner = CachePlanner()
    entire = SectorRead(SectorAddress(1000), SectorCount(128))
    planner.completed(entire, (CacheReadTiming(entire, 128.0),))
    latest = [1.0] * 128
    randomizer = random.Random(71517)
    for _ in range(300):
        offset = randomizer.randrange(124)
        count = randomizer.randrange(1, 5)
        seconds_per_sector = randomizer.choice((0.001, 0.1, 1.0, 10.0))
        part = SectorRead(SectorAddress(1000 + offset), SectorCount(count))
        planner.completed(part, (CacheReadTiming(part, count * seconds_per_sector),))
        latest[offset : offset + count] = [seconds_per_sector] * count
        for index, seconds in enumerate(latest):
            estimate = planner.estimated_seconds(
                SectorRead(SectorAddress(1000 + index), SectorCount(1))
            )
            assert estimate is not None and estimate + 1e-9 >= seconds

    planner.failed(SectorRead(SectorAddress(1060), SectorCount(1)))
    assert planner.estimated_seconds(entire) is None
    assert (
        planner.estimated_seconds(SectorRead(SectorAddress(1060), SectorCount(1)))
        is None
    )
