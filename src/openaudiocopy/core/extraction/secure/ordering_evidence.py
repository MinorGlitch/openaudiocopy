"""Project ordering uncertainty without turning it into accepted coordinates."""

from array import array
from bisect import bisect_left

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange


def merge_ordering_conflicts(
    *groups: tuple[tuple[int, int], ...],
) -> tuple[tuple[int, int], ...]:
    ranges: list[tuple[int, int]] = []
    for first, end in sorted(span for group in groups for span in group):
        if first >= end:
            continue
        if ranges and first <= ranges[-1][1]:
            previous, old_end = ranges.pop()
            first, end = previous, max(end, old_end)
        ranges.append((first, end))
    return tuple(ranges)


def project_ordering_conflicts(
    origins: array[int],
    ranges: tuple[tuple[int, int], ...],
    output_words: int,
    cancel: CancellationToken,
) -> tuple[tuple[int, int], ...]:
    """Cover output slots between established original-word bounds.

    Negative entries can include inserted slots with no template origin. They
    must remain inside the uncertain bounds. An unfinished ordering supplies no
    coordinates for its remaining output, so uncertainty can extend to its end.
    """
    if not ranges or output_words <= 0:
        return ()
    indices: list[int] = []
    positions: list[int] = []
    for index, position in enumerate(origins[:output_words]):
        if index % 1024 == 0:
            cancel.check()
        if position < 0:
            continue
        if positions and position <= positions[-1]:
            return ((0, output_words),)
        indices.append(index)
        positions.append(position)
    if not positions:
        return ((0, output_words),)

    projected = []
    for first, end in ranges:
        cancel.check()
        left = bisect_left(positions, first)
        right = bisect_left(positions, end)
        start = indices[left - 1] + 1 if left else 0
        stop = indices[right] if right < len(indices) else output_words
        if start == stop and left < len(indices):
            # A disputed word removed by ordering has no output slot. Keep the
            # boundary's neighboring words uncertain rather than losing it.
            start, stop = max(0, start - 1), min(output_words, stop + 1)
        if start < stop:
            projected.append((start, stop))
    return merge_ordering_conflicts(tuple(projected))


def frame_ordering_conflicts(
    origins: array[int],
    ranges: tuple[tuple[int, int], ...],
    first_word: int,
    wanted: SampleRange,
    cancel: CancellationToken,
) -> tuple[SampleRange, ...]:
    projected = project_ordering_conflicts(
        origins, ranges, first_word + wanted.frames * 2, cancel
    )
    frames = []
    for first, end in projected:
        start = max(0, (first - first_word) // 2)
        stop = min(wanted.frames, (end - first_word + 1) // 2)
        if start < stop:
            frames.append((start, stop))
    return tuple(
        SampleRange(SampleFramePosition(first), SampleFramePosition(end))
        for first, end in merge_ordering_conflicts(tuple(frames))
    )
