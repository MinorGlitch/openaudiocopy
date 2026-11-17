"""Durable extraction state; output files and drive reads have separate lifetimes."""

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from openaudiocopy.application.extraction_records import ExtractionRecords
from openaudiocopy.core.extraction.saved_audio import SavedAudio
from openaudiocopy.core.jobs.model import JobResult
from openaudiocopy.core.jobs.outputs import encoding_ready
from openaudiocopy.core.planning.plan import ExtractionPlan


class TaskStatus(StrEnum):
    READING = "Interrupted"
    PAUSED = "Paused"
    PUBLISHING = "Finishing outputs"
    CLEANING = "Finishing cleanup"
    HISTORY = "Saving library results"
    COMPLETE = "Complete"
    DISCARDING = "Discarding working audio"


@dataclass(frozen=True, slots=True)
class ExtractionTask:
    plan: ExtractionPlan
    working: Path
    device: int
    inode: int
    status: TaskStatus = TaskStatus.READING
    saved: SavedAudio | None = None
    append_limit: int | None = None
    attempt: int = 0
    current: JobResult | None = None
    previous: JobResult | None = None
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
    def needs_drive(self) -> bool:
        return (
            self.status
            not in (
                TaskStatus.PUBLISHING,
                TaskStatus.CLEANING,
                TaskStatus.HISTORY,
            )
            and not self.encoding_pending
        )
