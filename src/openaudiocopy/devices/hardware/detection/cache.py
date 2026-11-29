"""Test repeatable cache hits and bounded displacement across three disc zones."""

from dataclasses import dataclass, replace

from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.units import SectorAddress, SectorCount

from ..cache import CacheDirection, CachePlanner, SectorRead, audio_regions
from ..capabilities import CacheMethod, CacheRule
from .io import InconclusiveDetection, Samples, UnreadableProbe
from .model import CacheDetection, Finding, Outcome, unknown

# Seek-latency discrimination follows the experiment described by cdparanoia.
# Slow transfers alone cannot distinguish an uncached drive from a slow cache.
MIN_SEEK_SECONDS = 0.006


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
    ceiling: int = 64,
) -> SectorCount:
    # A transport can advertise a larger limit than its native commands deliver.
    # Select a demonstrated size; failures at damaged positions are not proof
    # that every larger request will fail elsewhere on the disc.
    maximum = min(samples.maximum, region.count // 3, ceiling, 64)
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


def _repeat_trials(
    samples: Samples,
    trials: tuple[CacheTrial, ...],
    rule: CacheRule,
    thresholds: dict[CacheTrial, float],
    *,
    c2: bool,
) -> bool:
    for trial in trials:
        target = trial.target
        for _ in range(3):
            samples.read(target, c2=c2)
            displaced = samples.independent(
                target, 1, rule, c2=c2, direction=trial.direction
            )
            repeated = samples.read(target, c2=c2)
            if (
                displaced.seconds < thresholds[trial]
                or displaced.seconds < 3 * repeated.seconds
            ):
                return False
    return True


def _resident_window_trials(
    samples: Samples,
    trials: tuple[CacheTrial, ...],
    rule: CacheRule,
    reset: CacheRule,
    thresholds: dict[CacheTrial, float],
    *,
    c2: bool,
) -> bool:
    # FIFO hits do not refresh insertion age. Populate part of the runtime
    # window first, then the target last, so cached displacement reads cannot
    # masquerade as eviction. Reset without reacquiring the target beforehand.
    for trial in trials:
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
        for resident in (1, rule.eviction_sectors // 2, rule.eviction_sectors - 1):
            samples.displace(target, 1, reset, direction=trial.direction)
            end = start + resident
            for position in range(start, end, rule.max_read_sectors):
                samples.read(position, min(rule.max_read_sectors, end - position))
            acquired = samples.read(target, c2=c2)
            if acquired.seconds < thresholds[trial]:
                return False
            displaced = samples.independent(
                target, 1, rule, c2=c2, direction=trial.direction
            )
            repeated = samples.read(target, c2=c2)
            if (
                displaced.seconds < thresholds[trial]
                or displaced.seconds < 3 * repeated.seconds
            ):
                return False
    return True


def _calibrate(
    samples: Samples,
    trials: tuple[CacheTrial, ...],
    rule: CacheRule,
    *,
    c2: bool,
) -> dict[CacheTrial, float] | None:
    thresholds: dict[CacheTrial, float] = {}
    for trial in trials:
        target = trial.target
        cold: list[float] = []
        warm: list[float] = []
        for _ in range(3):
            samples.read(target, c2=c2)
            cold.append(
                samples.independent(
                    target, 1, rule, c2=c2, direction=trial.direction
                ).seconds
            )
            warm.append(samples.read(target, c2=c2).seconds)
            # Transport overhead affects cached reads too. Compare populations
            # at the same disc position instead of imposing a 3 ms hit ceiling
            # or using an inner-track seek time to judge an outer-track read.
            threshold = max(MIN_SEEK_SECONDS, 3 * max(warm))
            if min(cold) < threshold:
                return None
        thresholds[trial] = threshold
    return thresholds


def detect_cache(
    samples: Samples, *, c2: bool = False, minimum: CacheRule | None = None
) -> CacheDetection:
    region = max(audio_regions(samples.session.layout), key=lambda item: item.count)
    maximum = min(8192, region.count // 2 - 256)
    if maximum < 16:
        return CacheDetection(
            unknown("Not enough contiguous audio for cache detection")
        )

    targets = samples.probe_targets(c2=c2)
    packet = _packet_limit(
        samples,
        targets,
        region,
        c2=c2,
        ceiling=minimum.max_read_sectors if minimum else 64,
    )
    candidates = sorted(
        {min(size, maximum) for size in (16, 64, 256, 1024, 4096, 8192)}
    )
    ahead_values = (0, 8, 32, 128)
    if minimum is not None:
        first = max(16, (minimum.eviction_sectors + 1) // 2)
        candidates = sorted(
            size for size in {*candidates, first} if first <= size <= maximum // 2
        )
        ahead_values = tuple(
            ahead for ahead in ahead_values if ahead >= minimum.read_ahead_sectors
        )
    detected = False
    calibration_observations = 0
    try:
        # Start small. Reading the maximum window before every timing pair
        # spends most of the run on discs whose cache needs only a short sweep.
        for extent in candidates:
            for ahead in ahead_values:
                rule = CacheRule(
                    method=CacheMethod.DISPLACE,
                    eviction_sectors=SectorCount(extent),
                    read_ahead_sectors=SectorCount(ahead),
                    max_read_sectors=packet,
                )
                reset = replace(
                    rule, eviction_sectors=SectorCount(min(4 * extent, maximum))
                )
                trials = _trials(samples, targets, reset)
                if not trials:
                    continue
                thresholds = _calibrate(samples, trials, rule, c2=c2)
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
                    samples, trials, conservative, thresholds, c2=c2
                ) and _resident_window_trials(
                    samples, trials, conservative, reset, thresholds, c2=c2
                ):
                    return CacheDetection(
                        Finding(
                            Outcome.YES,
                            "Repeated reads were faster at three disc positions. "
                            "Cache clearing before and after the target also passed "
                            "repeated and partially cached-window tests for this "
                            "disc and read format.",
                            9 * len(trials),
                        ),
                        conservative,
                    )
    except InconclusiveDetection as error:
        if not detected:
            raise
        return CacheDetection(
            Finding(
                Outcome.YES,
                f"Caching detected; cache-clearing tests did not finish: {error}",
                calibration_observations,
            )
        )

    if detected:
        return CacheDetection(
            Finding(
                Outcome.YES,
                "Caching detected, but no tested cache-clearing method worked",
                calibration_observations,
            )
        )
    return CacheDetection(
        unknown("Read timings did not distinguish cached reads from disc reads")
    )


def fit_cache_packet(samples: Samples, rule: CacheRule, *, c2: bool) -> CacheRule:
    """Keep the eviction geometry while fitting a new speed's transfer limit."""
    region = max(audio_regions(samples.session.layout), key=lambda item: item.count)
    count = _packet_limit(
        samples,
        samples.probe_targets(c2=c2),
        region,
        c2=c2,
        ceiling=rule.max_read_sectors,
    )
    return replace(rule, max_read_sectors=count)


def validate_cache_rule(
    samples: Samples, rule: CacheRule, *, c2: bool = False
) -> int | None:
    """Return completed timing comparisons, or None when the rule fails."""
    region = max(audio_regions(samples.session.layout), key=lambda item: item.count)
    maximum = min(8192, region.count // 2 - 256)
    if rule.eviction_sectors > maximum:
        return None
    targets = samples.probe_targets(c2=c2)
    if not _packet_readable(samples, targets, region, rule.max_read_sectors, c2=c2):
        return None
    reset = replace(
        rule, eviction_sectors=SectorCount(min(2 * rule.eviction_sectors, maximum))
    )
    trials = _trials(samples, targets, reset)
    if not trials:
        return None
    thresholds = _calibrate(samples, trials, rule, c2=c2)
    if thresholds is None:
        return None
    if _repeat_trials(
        samples, trials, rule, thresholds, c2=c2
    ) and _resident_window_trials(samples, trials, rule, reset, thresholds, c2=c2):
        return 9 * len(trials)
    return None
