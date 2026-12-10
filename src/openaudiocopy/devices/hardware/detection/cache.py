"""Test repeatable cache hits and bounded displacement across three disc zones."""

import statistics
from dataclasses import dataclass, replace

from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.units import SectorAddress, SectorCount

from ..cache import CacheDirection, CachePlanner, SectorRead, audio_regions
from ..capabilities import CacheMethod, CacheRule
from .io import InconclusiveDetection, Samples, UnreadableProbe
from .model import (
    CacheDetection,
    CacheTiming,
    CacheTimingStage,
    Finding,
    Outcome,
    unknown,
)

# Seek-latency discrimination follows the experiment described by cdparanoia.
# Slow transfers alone cannot distinguish an uncached drive from a slow cache.
MIN_SEEK_SECONDS = 0.006

# Read-ahead margins tested for each displacement extent.
READ_AHEAD_MARGINS = (0, 8, 32, 128)
RESET_READ_AHEAD = max(READ_AHEAD_MARGINS)


def _cached_seconds(warm: list[float]) -> float:
    """How long a read the drive serves from its cache takes: the median repeat.

    A drive can now and then read a sector it holds from the disc again. One
    such repeat must not stand for the cache, or no clearing rule passes.
    """
    return statistics.median(warm)


@dataclass(frozen=True, slots=True)
class CacheTrial:
    target: int
    direction: CacheDirection


def _packet_readable(
    samples: Samples,
    targets: tuple[int, ...],
    region: SectorRead,
    count: int,
    *,
    c2: bool,
) -> bool:
    """Require a completed target and clearing packet in two distinct zones."""
    if not 1 <= count <= min(samples.maximum, region.count // 3):
        return False
    successes = 0
    for target in targets:
        start = min(target, region.end - count)
        try:
            samples.read(start, count)
            if c2:
                samples.read(start, count, c2=True)
        except UnreadableProbe:
            continue
        except DeviceError as error:
            if error.code != DeviceErrorCode.UNSUPPORTED:
                raise
            # Some adapters reject a transfer length as an illegal request.
            return False
        successes += 1
        if successes == 2:
            return True
    return False


def _packet_limit(
    samples: Samples,
    targets: tuple[int, ...],
    region: SectorRead,
    *,
    c2: bool,
) -> SectorCount:
    # A transport can advertise a larger limit than its native commands deliver.
    # Select a demonstrated size; failures at damaged positions are not proof
    # that every larger request will fail elsewhere on the disc.
    maximum = min(samples.maximum, region.count // 3, 64)
    good, bad = 0, maximum + 1
    count = maximum
    while good + 1 < bad:
        if _packet_readable(samples, targets, region, count, c2=c2):
            good = count
        else:
            bad = count
        count = (good + bad) // 2
    if not good:
        raise UnreadableProbe("No usable read packet in two disc zones")
    return SectorCount(good)


def _trials(
    samples: Samples, targets: tuple[int, ...], reset: CacheRule
) -> tuple[CacheTrial, ...]:
    trials = []
    for target in targets:
        for direction in CacheDirection:
            try:
                CachePlanner().plan(
                    samples.session.layout,
                    SectorRead(SectorAddress(target), SectorCount(1)),
                    reset,
                    samples.maximum,
                    direction=direction,
                )
            except DeviceError as error:
                if error.code != DeviceErrorCode.UNSUPPORTED:
                    raise
            else:
                trials.append(CacheTrial(target, direction))

    # Use directions that fit the complete experiment, including its largest
    # reset window. A one-sector nearest-window probe alone may only test After,
    # while a larger extraction packet selects Before and triggers read-ahead.
    if {trial.target for trial in trials} != set(targets) or {
        trial.direction for trial in trials
    } != set(CacheDirection):
        return ()
    return tuple(trials)


def _timing(
    stage: CacheTimingStage,
    trial: CacheTrial,
    rule: CacheRule,
    *,
    cold: list[float],
    warm: list[float],
    after_reset: tuple[float, ...] = (),
    threshold: float,
    passed: bool,
) -> CacheTiming:
    return CacheTiming(
        stage=stage,
        eviction_sectors=rule.eviction_sectors,
        read_ahead_sectors=rule.read_ahead_sectors,
        direction=trial.direction,
        target=trial.target,
        cold_seconds=tuple(cold),
        warm_seconds=tuple(warm),
        after_reset_seconds=after_reset,
        threshold_seconds=threshold,
        passed=passed,
    )


def _repeat_timing(
    samples: Samples,
    trial: CacheTrial,
    rule: CacheRule,
    threshold: float,
) -> CacheTiming:
    target = trial.target
    cold: list[float] = []
    warm: list[float] = []
    passed = True
    for _ in range(3):
        samples.read(target)
        displaced = samples.independent(target, 1, rule, direction=trial.direction)
        repeated = samples.read(target)
        cold.append(displaced.seconds)
        warm.append(repeated.seconds)
        if displaced.seconds < threshold:
            passed = False
            break
    if passed:
        passed = min(cold) >= 3 * _cached_seconds(warm)

    return _timing(
        CacheTimingStage.REPEAT,
        trial,
        rule,
        cold=cold,
        warm=warm,
        threshold=threshold,
        passed=passed,
    )


def _repeat_trials(
    samples: Samples,
    trials: tuple[CacheTrial, ...],
    rule: CacheRule,
    thresholds: dict[CacheTrial, float],
    timings: list[CacheTiming],
) -> bool:
    for trial in trials:
        timing = _repeat_timing(samples, trial, rule, thresholds[trial])
        timings.append(timing)
        if not timing.passed:
            return False
    return True


def _resident_window_timing(
    samples: Samples,
    trial: CacheTrial,
    rule: CacheRule,
    reset: CacheRule,
    threshold: float,
) -> CacheTiming:
    target = trial.target
    window = (
        CachePlanner()
        .plan(
            samples.session.layout,
            SectorRead(SectorAddress(target), SectorCount(1)),
            rule,
            samples.maximum,
            direction=trial.direction,
        )
        .reads
    )
    start = window[0].start

    after_reset: list[float] = []
    cold: list[float] = []
    warm: list[float] = []
    passed = True
    for resident in (1, rule.eviction_sectors // 2, rule.eviction_sectors - 1):
        samples.displace(target, 1, reset, direction=trial.direction)
        end = start + resident
        for position in range(start, end, rule.max_read_sectors):
            samples.read(position, min(rule.max_read_sectors, end - position))
        acquired = samples.read(target)
        after_reset.append(acquired.seconds)
        if acquired.seconds < threshold:
            passed = False
            break

        displaced = samples.independent(target, 1, rule, direction=trial.direction)
        repeated = samples.read(target)
        cold.append(displaced.seconds)
        warm.append(repeated.seconds)
        if displaced.seconds < threshold:
            passed = False
            break
    if passed:
        passed = min(cold) >= 3 * _cached_seconds(warm)

    return _timing(
        CacheTimingStage.RESIDENT_WINDOW,
        trial,
        rule,
        cold=cold,
        warm=warm,
        after_reset=tuple(after_reset),
        threshold=threshold,
        passed=passed,
    )


def _resident_window_trials(
    samples: Samples,
    trials: tuple[CacheTrial, ...],
    rule: CacheRule,
    reset: CacheRule,
    thresholds: dict[CacheTrial, float],
    timings: list[CacheTiming],
) -> bool:
    # FIFO hits do not refresh insertion age. Populate part of the runtime
    # window first, then the target last, so cached displacement reads cannot
    # masquerade as eviction. Reset without reacquiring the target beforehand.
    for trial in trials:
        timing = _resident_window_timing(samples, trial, rule, reset, thresholds[trial])
        timings.append(timing)
        if not timing.passed:
            return False
    return True


def _calibration_timing(
    samples: Samples,
    trial: CacheTrial,
    rule: CacheRule,
) -> CacheTiming:
    target = trial.target
    cold: list[float] = []
    warm: list[float] = []
    passed = True
    for _ in range(3):
        samples.read(target)
        displaced = samples.independent(target, 1, rule, direction=trial.direction)
        repeated = samples.read(target)
        cold.append(displaced.seconds)
        warm.append(repeated.seconds)
        # A read after clearing that is quicker than any seek came from the cache.
        if displaced.seconds < MIN_SEEK_SECONDS:
            passed = False
            break

    # Transport overhead affects cached reads too. Compare populations at the
    # same disc position instead of imposing a 3 ms hit ceiling or using an
    # inner-track seek time to judge an outer-track read.
    threshold = max(MIN_SEEK_SECONDS, 3 * _cached_seconds(warm))
    if passed:
        passed = min(cold) >= threshold

    return _timing(
        CacheTimingStage.CALIBRATION,
        trial,
        rule,
        cold=cold,
        warm=warm,
        threshold=threshold,
        passed=passed,
    )


def _calibrate(
    samples: Samples,
    trials: tuple[CacheTrial, ...],
    rule: CacheRule,
    timings: list[CacheTiming],
) -> dict[CacheTrial, float] | None:
    thresholds: dict[CacheTrial, float] = {}
    for trial in trials:
        timing = _calibration_timing(samples, trial, rule)
        timings.append(timing)
        if not timing.passed:
            return None
        thresholds[trial] = timing.threshold_seconds
    return thresholds


def detect_cache(samples: Samples, *, c2_packets: bool = False) -> CacheDetection:
    """Find whether repeated reads come from a cache, and what clears it.

    The one rule serves reads with and without C2 pointers. With
    `c2_packets`, its command size is one the drive also delivers with them.
    """
    region = max(audio_regions(samples.session.layout), key=lambda item: item.count)
    maximum = min(8192, region.count // 2 - 256)
    if maximum < 16:
        return CacheDetection(
            unknown("Not enough contiguous audio for cache detection")
        )

    targets = samples.probe_targets()
    packet = _packet_limit(samples, targets, region, c2=c2_packets)
    candidates = sorted(
        {min(size, maximum) for size in (16, 64, 256, 1024, 4096, 8192)}
    )
    detected = False
    fitted = False
    calibration_observations = 0
    timings: list[CacheTiming] = []
    try:
        # Start small. Reading the maximum window before every timing pair
        # spends most of the run on discs whose cache needs only a short sweep.
        for extent in candidates:
            for ahead in READ_AHEAD_MARGINS:
                rule = CacheRule(
                    method=CacheMethod.DISPLACE,
                    eviction_sectors=SectorCount(extent),
                    read_ahead_sectors=SectorCount(ahead),
                    max_read_sectors=packet,
                )
                # The reset only prepares the resident-window test, so it keeps
                # the largest tested margin from the target. A drive reads on
                # past a command while the test's next short reads run; from a
                # reset ending nearer, that fresh read-ahead can reach the
                # target and look like a reset that left it in the cache.
                reset = replace(
                    rule,
                    eviction_sectors=SectorCount(min(4 * extent, maximum)),
                    read_ahead_sectors=SectorCount(RESET_READ_AHEAD),
                )
                trials = _trials(samples, targets, reset)
                if not trials:
                    continue
                fitted = True
                thresholds = _calibrate(samples, trials, rule, timings)
                if thresholds is None:
                    continue
                detected = True
                calibration_observations = 3 * len(trials)
                if 2 * extent > maximum:
                    continue

                # A cold scan alone is not an eviction bound for arbitrary
                # resident windows. Double the extent and test the actual rule
                # after preloading parts of its window and the target last.
                conservative = replace(rule, eviction_sectors=SectorCount(2 * extent))
                if _repeat_trials(
                    samples, trials, conservative, thresholds, timings
                ) and _resident_window_trials(
                    samples, trials, conservative, reset, thresholds, timings
                ):
                    return CacheDetection(
                        Finding(
                            Outcome.YES,
                            "Repeated reads were faster at three disc positions. "
                            "Cache clearing before and after the target also passed "
                            "repeated and partially cached-window tests for this "
                            "disc.",
                            9 * len(trials),
                        ),
                        conservative,
                        tuple(timings),
                    )
    except InconclusiveDetection as error:
        if not detected:
            return CacheDetection(unknown(str(error)), timings=tuple(timings))
        return CacheDetection(
            Finding(
                Outcome.YES,
                f"Caching detected; cache-clearing tests did not finish: {error}",
                calibration_observations,
            ),
            timings=tuple(timings),
        )

    if detected:
        return CacheDetection(
            Finding(
                Outcome.YES,
                "Caching detected, but no tested cache-clearing method worked",
                calibration_observations,
            ),
            timings=tuple(timings),
        )
    if not fitted:
        return CacheDetection(
            unknown(
                "No cache-clearing window fits both before and after "
                "the test positions on this disc"
            )
        )
    return CacheDetection(
        unknown("Read timings did not distinguish cached reads from disc reads"),
        timings=tuple(timings),
    )
