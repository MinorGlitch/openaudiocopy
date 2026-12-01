"""Compare distinctive overlapping audio across independently acquired boundaries."""

from ..cache import audio_regions
from ..capabilities import CacheRule
from .io import Samples
from .model import CacheDetection, Finding, Outcome, unknown
from .strategy import ASSUMED_CACHE_RULE

# Sectors of each comparison read, and the one of the first read that is
# looked for in the others. Read from a sector earlier or later, the anchor
# still has a whole sector on either side, so two reads that began up to 588
# frames apart are compared: Exact Audio Copy's test looks 580 frames each way.
READ_SECTORS = 5
ANCHOR_SECTOR = 2


def audio_targets(samples: Samples) -> tuple[int, ...]:
    region = max(audio_regions(samples.session.layout), key=lambda item: item.count)
    if region.count < 16:
        return ()
    # Intro silence and end fades are poor alignment anchors. Probe inside the
    # audio region; cache timing deliberately tests its edges separately.
    return tuple(region.start + region.count * part // 4 - 2 for part in (1, 2, 3))


def clearing_rule(cache: CacheDetection) -> CacheRule | None:
    """Return the cache clearing that makes two reads of one place independent.

    Where the cache test could not tell cached reads from disc reads, the
    window that reading assumes serves, as Exact Audio Copy's own test reads
    elsewhere between its reads without measuring a cache. A cache that was
    seen but never cleared leaves none: its repeats would show no shift.
    """
    if cache.rule is not None:
        return cache.rule
    if cache.caching.outcome == Outcome.INCONCLUSIVE:
        return ASSUMED_CACHE_RULE
    return None


def detect_stream(samples: Samples, cache: CacheDetection) -> Finding:
    rule = clearing_rule(cache)
    if rule is None:
        return unknown(
            "Independent acquisitions could not be established for stream detection"
        )
    if min(samples.maximum, rule.max_read_sectors) < READ_SECTORS:
        return unknown(
            "The measured transfer limit cannot fit the guarded overlap test"
        )

    comparisons = 0
    anchor_offset = ANCHOR_SECTOR * 2352
    for target in audio_targets(samples):
        reference = samples.independent(target, READ_SECTORS, rule).pcm
        anchor = reference[anchor_offset : anchor_offset + 2352]
        if len({anchor[i : i + 4] for i in range(0, len(anchor), 4)}) < 128:
            continue
        for start in (target - 1, target, target + 1):
            for _ in range(2):
                candidate = samples.independent(start, READ_SECTORS, rule).pcm
                position = candidate.find(anchor)
                if (
                    position < 0
                    or candidate.find(anchor, position + 1) >= 0
                    or position % 4
                ):
                    return unknown(
                        "Audio damage, repeated patterns or unplaced overlap "
                        "prevented comparison"
                    )
                comparisons += 1
                if position != (target - start) * 2352 + anchor_offset:
                    return Finding(
                        Outcome.NO,
                        "Read boundaries shifted between acquisitions",
                        comparisons,
                    )

    if comparisons < 12:
        return unknown(
            "Too little distinctive audio to establish accurate-stream behavior"
        )
    reason = "Distinctive overlaps kept their positions across varied read starts"
    if cache.rule is None:
        reason += (
            f". The cache was not measured; reads of "
            f"{rule.eviction_sectors} sectors elsewhere separated the comparisons"
        )
    return Finding(Outcome.YES, reason, comparisons)
