"""Measured clearing cost changes location, never eviction or acceptance."""

import math

import pytest

from openaudiocopy.core.models.units import SectorCount
from openaudiocopy.devices.hardware.cache import (
    CACHE_HISTORY_LIMIT,
    CacheDirection,
    CachePlanner,
    CacheReadTiming,
)
from openaudiocopy.devices.hardware.capabilities import CacheMethod, CacheRule

from .test_cache_failure_recovery import large_layout
from .test_cache_planner import span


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
