"""Measured clearing cost changes location, never eviction or acceptance."""

import math
import random
from dataclasses import replace

import pytest
from support.cache import RegionTimedBackend, large_layout, span
from support.scripted_drive import CachedBackend, CachedConnection

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import CachePreparationError, DeviceError, ReadBlock
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, TrackKind
from openaudiocopy.core.models.drive_speed import DriveSpeed
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.cache import (
    CACHE_HISTORY_LIMIT,
    CacheDirection,
    CachePlanner,
    CacheReadTiming,
    SectorRead,
)
from openaudiocopy.devices.hardware.capabilities import CacheMethod, CacheRule
from openaudiocopy.devices.hardware.session import HardwareSession


def remember(planner: CachePlanner, start: int, count: int, seconds: float) -> None:
    read = span(start, count)
    planner.completed(read, (CacheReadTiming(read, seconds),))


@pytest.mark.parametrize("scale", [0.001, 1.0, 1000.0])
@pytest.mark.parametrize("origin", [0, 20_000])
def test_slow_success_moves_to_measured_fast_window_without_shrinking(
    scale: float, origin: int
) -> None:
    planner = CachePlanner()
    rule = CacheRule(CacheMethod.DISPLACE, SectorCount(512))
    remember(planner, origin + 3000, 512, scale)
    # The window that ends at the target is the default; its first packets are slow.
    window = span(origin + 488, 512)
    planner.completed(
        window,
        tuple(
            CacheReadTiming(
                span(window.start + i * 64, 64), scale * (8 if i < 3 else 0.1)
            )
            for i in range(8)
        ),
    )
    plan = planner.plan(large_layout(), span(origin + 1000, 1), rule, SectorCount(64))
    assert plan.window == span(origin + 3000, 512)
    assert plan.estimated_seconds == pytest.approx(scale)
    assert plan.known_readable
    assert len(plan.reads) == 8
    assert all(read.count == 64 for read in plan.reads)
    assert not planner.failures


def test_cost_boundaries_find_fast_subwindow_inside_merged_readable_coverage() -> None:
    planner = CachePlanner()
    # The half of the default window nearest the target is slow.
    for start in range(1001, 2025, 64):
        remember(planner, start, 64, 8.0 if start >= 1769 else 0.1)
    rule = CacheRule(CacheMethod.DISPLACE, SectorCount(512))
    plan = planner.plan(large_layout(), span(2025, 1), rule, SectorCount(64))
    assert plan.window == span(1257, 512)
    assert plan.estimated_seconds == pytest.approx(0.8)
    assert planner.readable_ranges == (span(1001, 1024),)


def test_unknown_nearest_window_is_measured_before_cost_relocation() -> None:
    planner = CachePlanner()
    remember(planner, 3000, 512, 0.5)
    rule = CacheRule(CacheMethod.DISPLACE, SectorCount(512))
    plan = planner.plan(large_layout(), span(1000, 1), rule, SectorCount(64))
    assert plan.window == span(488, 512)
    assert plan.estimated_seconds is None


def test_small_difference_does_not_pay_for_an_extra_seek() -> None:
    planner = CachePlanner()
    remember(planner, 3000, 512, 0.9)
    remember(planner, 488, 512, 1.0)
    plan = planner.plan(
        large_layout(),
        span(1000, 1),
        CacheRule(CacheMethod.DISPLACE, SectorCount(512)),
        SectorCount(64),
    )
    assert plan.window == span(488, 512)
    assert plan.estimated_seconds == pytest.approx(1.0)


@pytest.mark.parametrize("seconds", [0.0, -1.0, math.nan, math.inf])
def test_invalid_timing_does_not_turn_readability_into_cost(seconds: float) -> None:
    planner = CachePlanner()
    remember(planner, 100, 32, seconds)
    assert planner.readable_ranges == (span(100, 32),)
    assert planner.estimated_seconds(span(100, 32)) is None


def test_partial_timing_is_not_extrapolated_across_unknown_audio() -> None:
    planner = CachePlanner()
    planner.completed(span(100, 32), (CacheReadTiming(span(100, 16), 0.1),))
    assert planner.estimated_seconds(span(100, 32)) is None
    remember(planner, 100, 16, 0.1)
    remember(planner, 117, 15, 0.1)
    assert planner.estimated_seconds(span(100, 32)) is None


def test_failed_range_invalidates_cost_and_speed_reset_keeps_safety_evidence() -> None:
    planner = CachePlanner()
    remember(planner, 100, 512, 1.0)
    planner.failed(span(200, 64))
    assert planner.estimated_seconds(span(100, 512)) is None
    ranges, failures = planner.readable_ranges, planner.failures
    planner.reset_timing()
    assert planner.estimated_seconds(span(100, 64)) is None
    assert planner.readable_ranges == ranges
    assert planner.failures == failures


def test_many_overlapping_measurements_preserve_older_fast_area_and_bound_state() -> (
    None
):
    planner = CachePlanner()
    remember(planner, 1000, 512, 0.1)
    for start in range(3000, 5000):
        remember(planner, start, 512, 10.0 + start / 10000)
        assert len(planner._costs) <= CACHE_HISTORY_LIMIT
    assert planner.estimated_seconds(span(1000, 512)) == pytest.approx(0.1)
    rule = CacheRule(CacheMethod.DISPLACE, SectorCount(512))
    assert planner.plan(
        large_layout(), span(4998, 1), rule, SectorCount(64)
    ).window == span(1000, 512)


@pytest.mark.parametrize("direction", [CacheDirection.BEFORE, CacheDirection.AFTER])
def test_timing_cannot_cross_protected_group_or_requested_direction(
    direction: CacheDirection,
) -> None:
    planner = CachePlanner()
    for start, seconds in [(1000, 1.0), (2488, 20.0), (3164, 20.0), (4000, 1.0)]:
        remember(planner, start, 512, seconds)
    target = span(3032, 100)
    rule = CacheRule(CacheMethod.DISPLACE, SectorCount(512), SectorCount(32))
    result = planner.plan(
        large_layout(), target, rule, SectorCount(64), direction=direction
    )
    assert result.window == span(
        1000 if direction == CacheDirection.BEFORE else 4000, 512
    )
    assert len(result.reads) == 8


def test_maximum_extent_with_single_sector_commands_keeps_timing_bounded() -> None:
    planner = CachePlanner()
    window = span(10000, 8192)
    planner.completed(
        window,
        tuple(
            CacheReadTiming(span(i, 1), 0.01) for i in range(window.start, window.end)
        ),
    )
    assert len(planner._costs) <= CACHE_HISTORY_LIMIT
    assert planner.estimated_seconds(window) == pytest.approx(81.92)


def test_measured_cost_changes_location_and_relearns_when_regions_change() -> None:
    backend = RegionTimedBackend()
    cancel = CancellationToken()
    rule = replace(backend.cache_rule(), eviction_sectors=SectorCount(16))
    drive = (
        HardwareService(backend)
        .load(backend.info.identifier, cancel)
        .with_cache_rule(rule)
    )
    elapsed = []
    windows = []
    with drive._open(
        drive.layout.media_id, cancel, drive.info, rule, backend.clock
    ) as session:
        assert isinstance(session, HardwareSession)
        # The session's first clearing window, 40-55, measures fast audio.
        session.read(SectorAddress(56), SectorCount(1), cancel, bypass_cache=True)
        assert backend.log == [(40, 8), (48, 8), (56, 1)]

        # An individual read is cleared only when it repeats returned audio,
        # so the target is first returned by a read that may come from the cache.
        session.read(SectorAddress(10), SectorCount(1), cancel)

        for attempt in range(4):
            if attempt == 2:
                backend.costs[11:28] = [0.001] * 17
                backend.costs[40:56] = [0.2] * 16
            before = backend.seconds
            command = len(backend.log)
            block = session.read(
                SectorAddress(10), SectorCount(1), cancel, bypass_cache=True
            )
            elapsed.append(backend.seconds - before)
            windows.append(backend.log[command : command + 2])
            assert len(backend.log) - command == 3
            assert block.fresh and block.acquisition_id == attempt + 2
            assert block.pcm == backend.raw[10 * 2352 : 11 * 2352]

    # No window fits before sector 10, so the nearest one follows the target.
    assert windows == [
        [(11, 8), (19, 8)],
        [(40, 8), (48, 8)],
        [(40, 8), (48, 8)],
        [(11, 8), (19, 8)],
    ]
    assert elapsed[1] < elapsed[0] / 4
    assert elapsed[3] < elapsed[2] / 4


def test_partial_clearing_does_not_publish_costs_or_freshness() -> None:
    backend = RegionTimedBackend()
    cancel = CancellationToken()
    rule = replace(backend.cache_rule(), eviction_sectors=SectorCount(16))
    drive = (
        HardwareService(backend)
        .load(backend.info.identifier, cancel)
        .with_cache_rule(rule)
    )
    backend.fail_at = 2
    after_failure: list[tuple[object, ...]] = []

    with drive._open(
        drive.layout.media_id, cancel, drive.info, rule, backend.clock
    ) as session:
        assert isinstance(session, HardwareSession)
        planner = session._cache_planner

        def record_after_failure() -> None:
            # The first command after the failed one starts the next window.
            if len(backend.log) == 3:
                after_failure.append(
                    (
                        planner.readable_ranges,
                        planner._costs,
                        planner._entry_seconds,
                        backend.physical_reads[10],
                    )
                )

        backend.after_read = record_after_failure
        block = session.read(
            SectorAddress(10), SectorCount(1), cancel, bypass_cache=True
        )

        # Only the sixteen sectors after the target can clear this cache. The
        # read of its first half published nothing when the second half failed.
        assert backend.log[:2] == [(11, 8), (19, 8)]
        assert after_failure == [((), (), None, 0)]

        # The same acquisition read the window again in four-sector packets of
        # 0.4 s each. The failed packet's sectors keep their size restriction.
        assert backend.log[2:] == [(11, 4), (15, 4), (19, 4), (23, 4), (10, 1)]
        window = SectorRead(SectorAddress(11), SectorCount(16))
        assert planner.estimated_seconds(window) == pytest.approx(1.6)
        assert planner._entry_seconds == pytest.approx(0.4)
        assert planner.readable_ranges == (
            SectorRead(SectorAddress(11), SectorCount(8)),
        )

    assert block.fresh and block.acquisition_id == 1
    assert block.pcm == backend.raw[10 * 2352 : 11 * 2352]
    assert backend.physical_reads[10] == 1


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
