"""Bounded history of read disputes without discarding verification requirements."""

from dataclasses import replace

from openaudiocopy.core.models.recovery import RecoveryReport
from openaudiocopy.core.models.units import SampleRange

MAX_CONFLICT_RANGES = 4096


class ReadConflicts:
    def __init__(self) -> None:
        self.ranges: list[SampleRange] = []
        self.compacted = False

    def include(self, incoming: tuple[SampleRange, ...]) -> None:
        if not incoming:
            return
        incoming = tuple(sorted(incoming, key=lambda item: item.start))
        if not self.ranges or self.ranges[-1].end <= incoming[0].start:
            pending = incoming
        else:
            pending = sorted((*self.ranges, *incoming), key=lambda item: item.start)
            self.ranges = []
        for span in pending:
            if self.ranges and span.start <= self.ranges[-1].end:
                old = self.ranges.pop()
                span = SampleRange(old.start, max(old.end, span.end))
            self.ranges.append(span)
        if len(self.ranges) > MAX_CONFLICT_RANGES:
            # Broadening coverage can refuse recovery, but never authorizes an
            # unchecked disputed frame. Truncating the list would be unsafe.
            self.ranges = [SampleRange(self.ranges[0].start, self.ranges[-1].end)]
            self.compacted = True

    def add_to(
        self, report: RecoveryReport, *, ordering: bool = False
    ) -> RecoveryReport:
        if ordering:
            ranges = report.conflicting_order_ranges
            compacted = report.conflicting_order_ranges_compacted
        else:
            ranges = report.conflicting_read_ranges
            compacted = report.conflicting_ranges_compacted
        combined = ReadConflicts()
        combined.include(ranges)
        combined.include(tuple(self.ranges))
        compacted = compacted or self.compacted or combined.compacted
        if ordering:
            return replace(
                report,
                conflicting_order_ranges=tuple(combined.ranges),
                conflicting_order_ranges_compacted=compacted,
            )
        return replace(
            report,
            conflicting_read_ranges=tuple(combined.ranges),
            conflicting_ranges_compacted=compacted,
        )
