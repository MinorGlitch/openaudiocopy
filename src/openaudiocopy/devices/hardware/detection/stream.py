"""Compare distinctive overlapping audio across independently acquired boundaries."""

from ..cache import audio_regions
from ..capabilities import CacheRule
from .io import Samples
from .model import Finding, Outcome, unknown


def audio_targets(samples: Samples) -> tuple[int, ...]:
    region = max(audio_regions(samples.session.layout), key=lambda item: item.count)
    if region.count < 16:
        return ()
    # Intro silence and end fades are poor alignment anchors. Probe inside the
    # audio region; cache timing deliberately tests its edges separately.
    return tuple(region.start + region.count * part // 4 - 2 for part in (1, 2, 3))


def detect_stream(samples: Samples, rule: CacheRule | None) -> Finding:
    if rule is None:
        return unknown(
            "Independent acquisitions could not be established for stream detection"
        )
    if min(samples.maximum, rule.max_read_sectors) < 4:
        return unknown(
            "The measured transfer limit cannot fit the guarded overlap test"
        )
    comparisons = 0
    for target in audio_targets(samples):
        reference = samples.independent(target, 4, rule).pcm
        # Keep guard audio on both sides even at the two varied read starts.
        # Otherwise a tiny shift can truncate the anchor and hide the shift.
        anchor_offset = 2352 + 1176
        anchor = reference[anchor_offset : anchor_offset + 2352]
        if len({anchor[i : i + 4] for i in range(0, len(anchor), 4)}) < 128:
            continue
        for start in (target - 1, target, target + 1):
            for _ in range(2):
                candidate = samples.independent(start, 4, rule).pcm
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
    return Finding(
        Outcome.YES,
        "Distinctive overlaps kept their positions across varied read starts",
        comparisons,
    )
