"""Durable extraction state; output files and drive reads have separate lifetimes."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path

from openaudiocopy.application.extraction_records import ExtractionRecords
from openaudiocopy.core.jobs.model import JobPhase, JobResult
from openaudiocopy.core.jobs.outputs import encoding_ready
from openaudiocopy.core.planning.plan import ExtractionPlan


class TaskStatus(StrEnum):
    READING = "Interrupted"
    STOPPED = "Stopped"
    PUBLISHING = "Finishing outputs"
    CLEANING = "Finishing cleanup"
    HISTORY = "Saving library results"
    COMPLETE = "Complete"
    DISCARDING = "Discarding working files"


@dataclass(frozen=True, slots=True)
class ExtractionTask:
    plan: ExtractionPlan
    working: Path
    device: int
    inode: int
    status: TaskStatus = TaskStatus.READING
    attempt: int = 0
    current: JobResult | None = None
    result: JobResult | None = None
    published: tuple[tuple[Path, str], ...] = ()
    publication: str | None = None
    publication_result: JobResult | None = None
    error: str = ""
    records: ExtractionRecords | None = None
    history_pending: bool = False
    notices: tuple[str, ...] = ()

    @property
    def identifier(self) -> str:
        return self.plan.job_id

    @property
    def encoding_pending(self) -> bool:
        return self.current is not None and encoding_ready(self.plan, self.current)

    @property
    def awaits_encoding(self) -> bool:
        """The audio was read, but its encoding stopped before it was done.

        Nothing is published while this holds: the files stay in the working
        folder until encoding is resumed and finishes, or the finished files
        are kept as they are.
        """
        return (
            self.status == TaskStatus.STOPPED
            and self.encoding_pending
            and self.current is not None
            and self.current.phase != JobPhase.COMPLETED
        )

    @property
    def can_finish(self) -> bool:
        """Fully read audio still awaits encoding, publication or cleanup.

        Drive reads are never continued; a read that stopped early is started again.
        """
        if self.status in (
            TaskStatus.PUBLISHING,
            TaskStatus.CLEANING,
            TaskStatus.HISTORY,
        ):
            return True

        return self.status == TaskStatus.STOPPED and self.encoding_pending


@dataclass(frozen=True, slots=True)
class UnreadableExtraction:
    """A saved extraction whose record this version cannot read.

    Its record was written by another version, or is damaged. What is known
    of it was stored beside the record: enough to show it and to remove its
    working folder, not to resume it.
    """

    identifier: str
    title: str
    # The state as it was saved, which this version may not know.
    status: str
    working: Path
    device: int
    inode: int
    publication: str | None
    saved: datetime
