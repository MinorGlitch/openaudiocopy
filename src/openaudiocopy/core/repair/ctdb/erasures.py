"""Disputed stereo-frame ranges as merged CTDB word intervals.

The native CTDB window maps them to suspect blocks in each word column.
"""

from openaudiocopy.core.models.units import SampleRange


class ErasureHints:
    def __init__(self, ranges: tuple[SampleRange, ...]) -> None:
        intervals: list[tuple[int, int]] = []
        for span in sorted(ranges, key=lambda item: item.start):
            if span.frames <= 0:
                raise ValueError("Erasure ranges must contain audio frames")
            start, end = span.start * 2, span.end * 2
            if intervals and start <= intervals[-1][1]:
                previous, previous_end = intervals.pop()
                intervals.append((previous, max(previous_end, end)))
            else:
                intervals.append((start, end))
        self.intervals = tuple(intervals)
