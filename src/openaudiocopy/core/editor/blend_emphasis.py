"""Combine emphasis states when audio from different sources shares a frame."""

from openaudiocopy.core.models.emphasis import (
    Emphasis,
    EmphasisRegion,
    merge_regions,
)


def combined_status(states: set[Emphasis]) -> Emphasis:
    if len(states) == 1:
        return next(iter(states))
    if Emphasis.CONFLICT in states:
        return Emphasis.CONFLICT
    if Emphasis.UNKNOWN in states:
        return Emphasis.UNKNOWN
    if Emphasis.PRESENT in states:
        return Emphasis.CONFLICT
    return Emphasis.ABSENT


def blend_emphasis(
    original: tuple[EmphasisRegion, ...],
    incoming: tuple[EmphasisRegion, ...],
    frames: int,
    *,
    keep_original: bool,
    keep_incoming: bool,
) -> tuple[EmphasisRegion, ...]:
    if not frames or not (original or incoming):
        return ()
    sources = []
    for enabled, regions in ((keep_original, original), (keep_incoming, incoming)):
        if enabled:
            sources.append(regions or (EmphasisRegion(0, frames, Emphasis.UNKNOWN),))
    if not sources:
        return (EmphasisRegion(0, frames, Emphasis.ABSENT),)

    boundaries = sorted({0, frames, *(r.end for s in sources for r in s)})
    positions = [0] * len(sources)
    result = []
    for first, end in zip(boundaries, boundaries[1:], strict=False):
        states = set()
        for index, regions in enumerate(sources):
            while regions[positions[index]].end <= first:
                positions[index] += 1
            states.add(regions[positions[index]].status)
        result.append(EmphasisRegion(first, end, combined_status(states)))
    return merge_regions(tuple(result))
