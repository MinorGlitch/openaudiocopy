"""Database recovery is separate from the original Test and Copy passes."""

from dataclasses import dataclass

from openaudiocopy.core.models.measurements import ExtractionMeasurements
from openaudiocopy.core.models.recovery import RecoveryReport
from openaudiocopy.core.models.units import SampleRange
from openaudiocopy.core.models.verification import VerificationResult
from openaudiocopy.core.repair.ctdb.analysis import RepairPlan


@dataclass(frozen=True, slots=True)
class CollectedRead:
    track: int
    recovery: RecoveryReport
    duration_seconds: float
    read_commands: int
    nonfresh_commands: int
    files: tuple[tuple[str, ExtractionMeasurements], ...]


@dataclass(frozen=True, slots=True)
class DatabaseRecovery:
    status: str
    detail: str
    method: str = ""
    source_sha256: str | None = None
    uncertain: tuple[SampleRange, ...] = ()
    checked: tuple[SampleRange, ...] = ()
    accuraterip: tuple[tuple[int, VerificationResult], ...] = ()
    repair: RepairPlan | None = None
    reads: tuple[CollectedRead, ...] = ()

    @property
    def completed(self) -> bool:
        return self.status == "Completed"
