"""Look for repeatable fast hits and test bounded displacement on both disc ends."""

from dataclasses import replace
from statistics import median

from openaudiocopy.core.models.units import SectorAddress, SectorCount

from ..cache import SectorRead, audio_regions, displacement_reads
from ..capabilities import CacheMethod, CacheRule
from .io import Samples
from .model import CacheDetection, Finding, Outcome, unknown

# Seek-latency discrimination follows the experiment described by cdparanoia.
# Slow transfers alone cannot distinguish an uncached drive from a slow cache.
MIN_SEEK_SECONDS = 0.006


def _repeat_trials(
    samples: Samples,
    targets: tuple[int, ...],
    rule: CacheRule,
    threshold: float,
    *,
    c2: bool,
) -> bool:
    for target in targets:
        for _ in range(3):
            samples.read(target, c2=c2)
            displaced = samples.independent(target, 1, rule, c2=c2)
            repeated = samples.read(target, c2=c2)
            if (
                displaced.seconds < threshold
                or repeated.seconds >= MIN_SEEK_SECONDS / 2
            ):
                return False
    return True


def _resident_window_trials(
    samples: Samples,
    targets: tuple[int, ...],
    rule: CacheRule,
    reset: CacheRule,
    threshold: float,
    *,
    c2: bool,
) -> bool:
    # FIFO hits do not refresh insertion age. Populate part of the runtime
    # window first, then the target last, so cached displacement reads cannot
    # masquerade as eviction. Reset without reacquiring the target beforehand.
    for target in targets:
        window = displacement_reads(
            samples.session.layout,
            SectorRead(SectorAddress(target), SectorCount(1)),
            rule,
            samples.maximum,
        )
        start = window[0].start
        for resident in (1, rule.eviction_sectors // 2, rule.eviction_sectors - 1):
            samples.displace(target, 1, reset)
            end = start + resident
            for position in range(start, end, samples.maximum):
                samples.read(position, min(samples.maximum, end - position))
            acquired = samples.read(target, c2=c2)
            if acquired.seconds < threshold:
                return False
            displaced = samples.independent(target, 1, rule, c2=c2)
            repeated = samples.read(target, c2=c2)
            if (
                displaced.seconds < threshold
                or repeated.seconds >= MIN_SEEK_SECONDS / 2
            ):
                return False
    return True


def detect_cache(samples: Samples, *, c2: bool = False) -> CacheDetection:
    region = max(audio_regions(samples.session.layout), key=lambda item: item.count)
    maximum = min(8192, region.count // 2 - 256)
    if maximum < 16:
        return CacheDetection(
            unknown("Not enough contiguous audio for cache detection")
        )

    targets = (region.start + 4, region.start + region.count // 2, region.end - 5)
    cold: list[float] = []
    warm: list[float] = []
    baseline = CacheRule(
        method=CacheMethod.DISPLACE,
        eviction_sectors=SectorCount(maximum),
        read_ahead_sectors=SectorCount(128),
    )
    for target in targets:
        for _ in range(3):
            first = samples.independent(target, 1, baseline, c2=c2)
            again = samples.read(target, c2=c2)
            cold.append(first.seconds)
            warm.append(again.seconds)

    # Every comparison must discriminate; averages must not hide hit/miss mixtures.
    if (
        min(cold) < MIN_SEEK_SECONDS
        or max(warm) >= MIN_SEEK_SECONDS / 2
        or min(cold) < 3 * max(warm)
    ):
        return CacheDetection(
            unknown(
                "Cache timing is inconclusive; "
                "slow repeats do not establish an uncached drive"
            )
        )

    threshold = max(MIN_SEEK_SECONDS, median(cold) * 0.65)
    candidates = sorted(
        {min(size, maximum) for size in (16, 64, 256, 1024, 4096, 8192)}
    )
    for extent in candidates:
        for ahead in (0, 8, 32, 128):
            rule = CacheRule(
                method=CacheMethod.DISPLACE,
                eviction_sectors=SectorCount(extent),
                read_ahead_sectors=SectorCount(ahead),
                max_read_sectors=samples.maximum,
            )
            if not _repeat_trials(samples, targets, rule, threshold, c2=c2):
                continue
            # A successful cold scan is not an eviction bound for arbitrary
            # resident windows. Reserve twice that extent and test the actual
            # rule from adverse initial states before allowing fresh votes.
            if 2 * extent > maximum:
                continue
            conservative = replace(rule, eviction_sectors=SectorCount(2 * extent))
            if _repeat_trials(
                samples, targets, conservative, threshold, c2=c2
            ) and _resident_window_trials(
                samples, targets, conservative, baseline, threshold, c2=c2
            ):
                return CacheDetection(
                    Finding(
                        Outcome.YES,
                        "Fast repeat hits and renewed seek latency "
                        "after displacement at three positions. "
                        "The enlarged bound also passed "
                        "partially resident-window trials. "
                        "Bounds are empirical for this disc and read format.",
                        27,
                    ),
                    conservative,
                )
    return CacheDetection(
        Finding(
            Outcome.YES, "Caching detected, but no tested displacement rule worked", 9
        )
    )
