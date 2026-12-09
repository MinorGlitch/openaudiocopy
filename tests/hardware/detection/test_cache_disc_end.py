"""The cache test on a drive whose cache is unreliable at the disc's end.

A USB DVD writer (firmware JQ3M) sometimes reread a sector it held in its
cache when that sector lay five sectors before the lead-out. Measured on
Linux, one run found a larger cache rule than Windows had, and another ran
out of time without a rule. The timings below are from those runs.
"""

from typing import cast

import pytest
from support.scripted_drive import DetectionBackend

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.units import SectorCount
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.cache import CacheDirection
from openaudiocopy.devices.hardware.capabilities import CacheMethod, CacheRule
from openaudiocopy.devices.hardware.detection import cache as cache_test
from openaudiocopy.devices.hardware.detection.io import (
    SURROUNDING_SECTORS,
    Observation,
    Samples,
)
from openaudiocopy.devices.hardware.detection.model import Outcome
from openaudiocopy.devices.hardware.detection.run import detect

MS = 0.001
RULE = CacheRule(
    CacheMethod.DISPLACE,
    eviction_sectors=SectorCount(16),
    read_ahead_sectors=SectorCount(32),
    max_read_sectors=SectorCount(64),
)
TRIAL = cache_test.CacheTrial(350804, CacheDirection.BEFORE)


class TimedReads:
    """Answers a cache test's reads with the times a drive took for them.

    Each comparison reads the target, clears the cache and reads it again
    (cold), then repeats the read at once (warm).
    """

    def __init__(self, cold: list[float], warm: list[float]) -> None:
        self.cold = iter(cold)
        self.reads = iter(seconds for value in warm for seconds in (MS, value))

    def read(self, start: int, count: int = 1, *, c2: bool = False) -> Observation:
        return Observation(b"", None, next(self.reads))

    def independent(
        self,
        start: int,
        count: int,
        rule: CacheRule,
        *,
        c2: bool = False,
        direction: CacheDirection | None = None,
    ) -> Observation:
        return Observation(b"", None, next(self.cold))


def samples(cold: list[float], warm: list[float]) -> Samples:
    return cast(Samples, TimedReads(cold, warm))


def test_test_positions_keep_away_from_the_lead_out() -> None:
    backend = DetectionBackend()
    backend.slow_cached_near_lead_out = 8
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)

    result = detect(drive, token, clock=backend.clock)

    assert result.cache.caching.outcome == Outcome.YES
    assert result.cache.rule is not None
    assert result.cache.rule.eviction_sectors == 32
    lead_out = drive.layout.lead_out
    assert all(
        item.target < lead_out - SURROUNDING_SECTORS for item in result.cache.timings
    )


@pytest.mark.parametrize(
    ("cold", "warm"),
    [
        # Linux, first run: one repeat out of three missed the cache.
        ([37.3, 37.0, 35.0], [2.4, 2.7, 23.6]),
        # Linux, second run, the same position: a repeat missed in the middle.
        ([23.5, 23.8, 24.1], [2.4, 20.9, 2.5]),
    ],
)
def test_one_repeat_that_missed_the_cache_does_not_fail_calibration(
    cold: list[float], warm: list[float]
) -> None:
    timing = cache_test._calibration_timing(
        samples([value * MS for value in cold], [value * MS for value in warm]),
        TRIAL,
        RULE,
    )

    assert timing.passed
    assert timing.threshold_seconds == pytest.approx(3 * sorted(warm)[1] * MS)


def test_one_repeat_that_missed_the_cache_does_not_fail_a_repeated_trial() -> None:
    # Linux, second run: the repeated trial of the 128-sector rule.
    timing = cache_test._repeat_timing(
        samples([27.2 * MS, 27.2 * MS, 26.6 * MS], [2.8 * MS, 2.3 * MS, 20.0 * MS]),
        TRIAL,
        RULE,
        threshold=7.6 * MS,
    )

    assert timing.passed


def test_repeats_slower_than_reads_after_clearing_still_fail() -> None:
    # Most repeats as slow as the reads after clearing: no cache was shown.
    timing = cache_test._calibration_timing(
        samples([24.0 * MS, 25.0 * MS, 24.5 * MS], [23.0 * MS, 2.4 * MS, 24.0 * MS]),
        TRIAL,
        RULE,
    )

    assert not timing.passed


def test_a_read_after_clearing_quicker_than_a_seek_fails_at_once() -> None:
    timing = cache_test._calibration_timing(
        samples([2.5 * MS], [2.3 * MS]), TRIAL, RULE
    )

    assert not timing.passed
    assert timing.cold_seconds == pytest.approx((2.5 * MS,))
