"""Merge sample ranges while keeping their number bounded."""

from .units import SampleRange

MAX_RANGES = 4096


class MergedRanges:
    def __init__(self) -> None:
        self.ranges: list[SampleRange] = []

    def include(self, incoming: tuple[SampleRange, ...]) -> None:
        if not incoming:
            return

        pending = sorted((*self.ranges, *incoming), key=lambda item: item.start)
        self.ranges = []
        for span in pending:
            if self.ranges and span.start <= self.ranges[-1].end:
                old = self.ranges.pop()
                span = SampleRange(old.start, max(old.end, span.end))
            self.ranges.append(span)

        if len(self.ranges) > MAX_RANGES:
            # One broad range still covers every included frame. Dropping
            # entries would not.
            self.ranges = [SampleRange(self.ranges[0].start, self.ranges[-1].end)]
