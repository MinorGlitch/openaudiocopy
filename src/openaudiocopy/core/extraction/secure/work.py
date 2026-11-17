"""One acquisition allowance shared by an original region and every descendant."""

from collections.abc import Callable
from dataclasses import replace

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.saved_audio import ReadWork
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange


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
        total = sum(span.frames for span in unresolved)
        requested = sum(
            max(0, min(span.end, source.end) - max(span.start, source.start))
            for span in unresolved
        )
        if not remaining or not total or not requested:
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
