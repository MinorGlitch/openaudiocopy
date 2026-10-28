"""A reviewed CTDB repair is tied to one source and one current output set."""

from dataclasses import dataclass
from pathlib import Path

from openaudiocopy.core.jobs.model import JobResult, OutputFileResult
from openaudiocopy.core.planning.plan import ExtractionPlan
from openaudiocopy.core.repair.ctdb.analysis import RepairPlan
from openaudiocopy.core.repair.ctdb.records import RecoveryRecord
from openaudiocopy.core.repair.model import RepairAudio
from openaudiocopy.core.verification.ctdb.accumulator import CTDBAccumulator
from openaudiocopy.core.verification.ctdb.model import CTDBDatabase


@dataclass(frozen=True, slots=True)
class RepairContext:
    plan: ExtractionPlan
    original: JobResult
    source: RepairAudio
    audio: CTDBAccumulator
    database: CTDBDatabase
    file_hashes: tuple[tuple[Path, str], ...]


@dataclass(frozen=True, slots=True)
class RepairProposal:
    context: RepairContext
    repair: RepairPlan
    recovery: RecoveryRecord


@dataclass(frozen=True, slots=True)
class RepairOutcome:
    report_path: Path
    log_path: Path | None
    outputs: tuple[OutputFileResult, ...]
    corrected_frames: int
    log_text: str
    warnings: tuple[str, ...] = ()
