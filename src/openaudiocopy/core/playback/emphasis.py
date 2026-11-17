"""Audible PCM with bounded filter lead-in; source samples stay untouched."""

from collections.abc import Callable

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.emphasis import Emphasis, EmphasisRegion, merge_regions
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.pcm.emphasis import PREROLL_FRAMES, EmphasisProcessor

from .source import PlaybackSource


def stream_audible(
    source: PlaybackSource,
    ranges: tuple[SampleRange, ...],
    regions: tuple[EmphasisRegion, ...],
    cancel: CancellationToken,
    consume: Callable[[bytes], None],
) -> None:
    active = tuple(r for r in merge_regions(regions) if r.status == Emphasis.PRESENT)
    if not active:
        source.stream(ranges, cancel, consume)
        return

    for requested in ranges:
        cancel.check()
        if requested.frames:
            _stream_range(source, requested, active, cancel, consume)


def _stream_range(
    source: PlaybackSource,
    requested: SampleRange,
    active: tuple[EmphasisRegion, ...],
    cancel: CancellationToken,
    consume: Callable[[bytes], None],
) -> None:
    first = int(requested.start)
    for region in active:
        if region.start <= first < region.end:
            first = max(region.start, first - PREROLL_FRAMES)
            break

    # Change filtering inside decoded blocks. Restarting a decoder at each
    # emphasis boundary can cost more time than the audio being played.
    regions = _relative_regions(active, first, requested.end)
    processor = EmphasisProcessor(regions, requested.end - first, cancel)
    discard = (requested.start - first) * 4

    def receive(pcm: bytes) -> None:
        nonlocal discard
        filtered = processor.process(pcm)
        count = min(discard, len(filtered))
        discard -= count
        if count < len(filtered):
            consume(filtered[count:])

    source.stream(
        (SampleRange(SampleFramePosition(first), requested.end),),
        cancel,
        receive,
    )
    processor.finish()


def _relative_regions(
    active: tuple[EmphasisRegion, ...], start: int, end: int
) -> tuple[EmphasisRegion, ...]:
    regions = []
    position = start
    for region in active:
        left, right = max(position, region.start), min(end, region.end)
        if left >= right:
            continue
        if position < left:
            regions.append(
                EmphasisRegion(position - start, left - start, Emphasis.ABSENT)
            )
        regions.append(EmphasisRegion(left - start, right - start, Emphasis.PRESENT))
        position = right
    if position < end:
        regions.append(EmphasisRegion(position - start, end - start, Emphasis.ABSENT))
    return tuple(regions)
