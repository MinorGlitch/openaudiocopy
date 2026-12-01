"""Clearing history represents readable ranges rather than one moving window."""

import random
from dataclasses import replace

import pytest
from support.cache import large_layout, span
from support.scripted_drive import CachedBackend, CachedConnection

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.cache import (
    CACHE_HISTORY_LIMIT,
    CachePlanner,
    SectorRead,
)
from openaudiocopy.devices.hardware.capabilities import CacheMethod, CacheRule
from openaudiocopy.devices.hardware.interfaces import AudioTransfer
from openaudiocopy.devices.hardware.session import HardwareSession


@pytest.mark.parametrize("extent", [8, 32, 512, 8192])
@pytest.mark.parametrize("origin", [0, 20_000])
def test_failures_on_both_sides_preserve_older_readable_alternative(
    extent: int,
    origin: int,
) -> None:
    planner = CachePlanner()
    target = span(origin + 6 * extent, 1)
    rule = CacheRule(CacheMethod.DISPLACE, SectorCount(extent))
    older = span(origin + extent, extent)
    before = span(target.start - extent, extent)
    after = span(target.end, extent)
    planner.completed(older, ())
    # Hundreds of successful recent repeats must not replace distinct older
    # readable coverage with hundreds of copies of two now-unreliable windows.
    for _ in range(200):
        planner.completed(before, ())
        planner.completed(after, ())
    planner.failed(span(before.start, min(64, extent)))
    planner.failed(span(after.start, min(64, extent)))

    plan = planner.plan(large_layout(), target, rule, SectorCount(64))
    assert plan.window == older
    assert plan.known_readable
    assert sum(read.count for read in plan.reads) == extent
    assert len(plan.reads) == (extent + 63) // 64
    assert all(
        not read.overlaps(failed) for read in plan.reads for failed in planner.failures
    )


def test_overlapping_successes_merge_without_losing_readable_tails() -> None:
    planner = CachePlanner()
    for start in range(10_000, 12_000):
        planner.completed(span(start, 512), ())
    assert planner.readable_ranges == (span(10_000, 2511),)

    planner.failed(span(11_000, 64))
    assert set(planner.readable_ranges) == {span(10_000, 1000), span(11_064, 1447)}
    # Later success does not erase the failed command's packet-size evidence.
    planner.completed(span(10_900, 512), ())
    assert set(planner.readable_ranges) == {span(10_000, 1000), span(11_064, 1447)}
    target = span(11_000, 64)
    rule = CacheRule(CacheMethod.DISPLACE, SectorCount(512), SectorCount(32))
    plan = planner.plan(large_layout(), target, rule, SectorCount(64))
    assert len(plan.reads) == 8
    assert plan.window is not None
    assert plan.window.end <= target.start - 32 or plan.window.start >= target.end + 32


def test_merged_ranges_do_not_bridge_failed_or_unobserved_gaps() -> None:
    planner = CachePlanner()
    planner.completed(span(100, 10), ())
    planner.completed(span(111, 10), ())
    assert len(planner.readable_ranges) == 2
    planner.completed(span(110, 1), ())
    assert planner.readable_ranges == (span(100, 21),)
    planner.failed(span(110, 1))
    assert set(planner.readable_ranges) == {span(100, 10), span(111, 10)}


@pytest.mark.parametrize("seed", range(12))
def test_readable_coverage_matches_independent_sector_set(seed: int) -> None:
    randomizer = random.Random(seed)
    planner = CachePlanner()
    expected: set[int] = set()
    excluded: set[int] = set()
    for i in range(100):
        start = randomizer.randrange(128)
        count = randomizer.randrange(1, 16)
        sectors = set(range(start, start + count))
        if i % 3 == 0:
            planner.failed(span(start, count))
            expected -= sectors
            excluded |= sectors
        else:
            planner.completed(span(start, count), ())
            expected |= sectors - excluded
        actual = set()
        for region in planner.readable_ranges:
            values = set(range(region.start, region.end))
            assert not actual.intersection(values)
            actual.update(values)
        assert actual == expected


def test_history_limits_preserve_recent_disjoint_ranges_and_bound_failures() -> None:
    planner = CachePlanner()
    for i in range(CACHE_HISTORY_LIMIT + 20):
        planner.completed(span(i * 100, 16), ())
    assert len(planner.readable_ranges) == CACHE_HISTORY_LIMIT
    assert planner.readable_ranges[0] == span((CACHE_HISTORY_LIMIT + 19) * 100, 16)
    assert span(0, 16) not in planner.readable_ranges
    for i in range(CACHE_HISTORY_LIMIT + 20):
        planner.failed(span(i * 100 + 4, 4))
        assert len(planner.readable_ranges) <= CACHE_HISTORY_LIMIT
    assert len(planner.failures) == CACHE_HISTORY_LIMIT


def test_new_rule_requires_its_full_extent_even_with_readable_history() -> None:
    planner = CachePlanner()
    planner.completed(span(1000, 16), ())
    planner.failed(span(2020, 8))
    rule = CacheRule(CacheMethod.DISPLACE, SectorCount(32))
    result = planner.plan(large_layout(), span(2000, 1), rule, SectorCount(64))
    assert result.window is not None and result.window.count == 32
    assert not result.known_readable
    assert sum(read.count for read in result.reads) == 32


class ChangingClearingConnection(CachedConnection):
    def read_audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
    ) -> AudioTransfer:
        cancel.check()
        assert isinstance(self.source, ChangingClearingBackend)
        if any(start <= bad < start + count for bad in self.source.bad_sectors):
            self.source.log.append((start, count))
            raise DeviceError(
                DeviceErrorCode.READ_FAILED, "Clearing area became unreadable"
            )
        return super().read_audio(
            start, count, cancel, bypass_cache=bypass_cache, c2=c2
        )


class ChangingClearingBackend(CachedBackend):
    def __init__(self) -> None:
        super().__init__(capacity=8, read_ahead=2)
        self.bad_sectors: tuple[int, ...] = ()

    def connect(
        self, identifier: str, cancel: CancellationToken
    ) -> ChangingClearingConnection:
        assert identifier == self.info.identifier
        cancel.check()
        connection = ChangingClearingConnection(self)
        self.connections.append(connection)
        return connection


def test_both_nearby_failures_preserve_older_overlapping_coverage() -> None:
    backend = ChangingClearingBackend()
    cancel = CancellationToken()
    rule = replace(backend.cache_rule(), eviction_sectors=SectorCount(16))
    drive = (
        HardwareService(backend)
        .load(backend.info.identifier, cancel)
        .with_cache_rule(rule)
    )
    elapsed = 0.0

    def after_read() -> None:
        nonlocal elapsed
        elapsed += 1.0

    # Every command takes one second, so measured cost favours no window.
    backend.after_read = after_read

    with drive.open(drive.layout.media_id) as session:
        assert isinstance(session, HardwareSession)
        session._clock = lambda: elapsed

        # The first read of the session and the repeat of sector 60 each clear
        # the cache with the sixteen sectors that end two before the target.
        for target in (44, 60, 60):
            session.read(
                SectorAddress(target), SectorCount(1), cancel, bypass_cache=True
            )
        assert session._cache_planner.readable_ranges == (
            SectorRead(SectorAddress(26), SectorCount(32)),
        )

        backend.bad_sectors = (5, 30)
        backend.corrupt_first.add(20)
        # An ordinary read returns the wrong audio and leaves it cached.
        cached = session.read(SectorAddress(20), SectorCount(1), cancel)
        assert cached.pcm != backend.raw[20 * 2352 : 21 * 2352]

        before = len(backend.log)
        block = session.read(
            SectorAddress(20), SectorCount(1), cancel, bypass_cache=True
        )
        readable = session._cache_planner.readable_ranges

    # The window before the target holds sector 5. The older coverage supplies
    # sectors 26 to 42 after the target, which hold sector 30; without the
    # failed packet it still supplies sectors 34 to 50, and those clear the
    # cache.
    assert backend.log[before:-1] == [
        (2, 8),
        (26, 8),
        (34, 8),
        (42, 8),
    ]
    assert readable == (SectorRead(SectorAddress(34), SectorCount(24)),)
    assert block.acquisition_id == 4 and block.fresh
    assert block.pcm == backend.raw[20 * 2352 : 21 * 2352]
    assert backend.physical_reads[20] == 2
