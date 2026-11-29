"""One acquisition allowance shared by an original region and every descendant."""

from collections.abc import Callable
from dataclasses import replace

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.saved_audio import ReadWork
from openaudiocopy.core.models.units import (
    FRAMES_PER_SECTOR,
    SampleFramePosition,
    SampleRange,
)


class RecoveryWork:
    def __init__(
        self,
        records: tuple[ReadWork, ...] = (),
        save: Callable[[ReadWork, CancellationToken], None] | None = None,
    ) -> None:
        self._records: dict[SampleRange, ReadWork] = {}
        self._save = save
        self.spent = 0
        for record in records:
            self._add(record)
            self.spent += record.attempts

    def _add(self, record: ReadWork) -> None:
        if any(
            old.start < record.source.end and record.source.start < old.end
            for old in self._records
        ):
            raise ValueError("Recovery work owners overlap")
        self._records[record.source] = record

    def owner(self, source: SampleRange) -> ReadWork:
        for span, record in self._records.items():
            if span.start <= source.start and source.end <= span.end:
                return record
        record = ReadWork(source=source, attempts=0)
        self._add(record)
        return record

    def boundaries(self, source: SampleRange) -> tuple[SampleFramePosition, ...]:
        return tuple(
            edge
            for span in self._records
            for edge in (span.start, span.end)
            if source.start < edge < source.end
        )

    def remaining(self, source: SampleRange, limit: int) -> int:
        return max(0, limit - self.owner(source).attempts)

    def allowance(
        self,
        source: SampleRange,
        limit: int,
        unresolved: tuple[SampleRange, ...],
    ) -> int:
        """Give a child its share of remaining work, leaving siblings a turn."""
        remaining = self.remaining(source, limit)
        if not remaining:
            return 0

        # A single missing frame requires a sector read. Multiple holes in that
        # sector share the same command, regardless of how many frames are lost.
        total = requested = 0
        covered_end: int | None = None
        child_start = source.start // FRAMES_PER_SECTOR
        child_end = source.end // FRAMES_PER_SECTOR
        for span in sorted(unresolved, key=lambda item: item.start):
            if not span.frames:
                continue
            first = span.start // FRAMES_PER_SECTOR
            end = (span.end + FRAMES_PER_SECTOR - 1) // FRAMES_PER_SECTOR
            if covered_end is not None:
                first = max(first, covered_end)
            if first < end:
                total += end - first
                requested += max(0, min(child_end, end) - max(child_start, first))
                covered_end = end
        if not requested:
            return 0
        return min(remaining, (remaining * requested + total - 1) // total)

    def charge(
        self, source: SampleRange, limit: int, cancel: CancellationToken
    ) -> None:
        cancel.check()
        previous = self.owner(source)
        if previous.attempts >= limit:
            raise ValueError("Recovery acquisition allowance is exhausted")
        work = replace(previous, attempts=previous.attempts + 1)
        # Persist before dispatch. Cancellation or a command failure cannot
        # refund work, while replaying existing PCM never reaches this method.
        self._records[work.source] = work
        self.spent += 1
        if self._save is not None:
            self._save(work, cancel)
