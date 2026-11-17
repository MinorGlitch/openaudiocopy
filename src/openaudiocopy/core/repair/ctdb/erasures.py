"""Map disputed stereo-frame ranges to bounded CTDB word-column positions."""

from openaudiocopy.core.models.units import SampleRange

from .records import LANES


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
        self._intervals = tuple(intervals)

    def column(
        self, start_word: int, lane: int, blocks: int, maximum: int
    ) -> tuple[int, ...]:
        positions: list[int] = []
        origin = start_word + lane
        for start, end in self._intervals:
            first = max(0, -((origin - start) // LANES))
            stop = min(blocks, -((origin - end) // LANES))
            if stop <= first:
                continue
            if len(positions) + stop - first > maximum:
                # Broad or compacted histories are not precise enough for this
                # column. Never truncate them into an apparently useful subset.
                return ()
            positions.extend(range(first, stop))
        return tuple(positions)
