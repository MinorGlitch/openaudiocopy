"""Assess corrections and prepare fully checked replacements for a saved album."""

from dataclasses import dataclass, replace
from pathlib import Path

from openaudiocopy.audiofiles.repair import write_repaired
from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.repair.ctdb.analysis import RepairPlan, analyze
from openaudiocopy.core.repair.ctdb.patch import AudioPatch
from openaudiocopy.core.repair.ctdb.records import RecoveryRecord
from openaudiocopy.core.repair.ctdb.validation import validate_plan, validate_repaired
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.outputs.replacement import Replacement, file_sha256

from .model import Progress, RipCheck, RipFile
from .prepare import validate_sources
from .verification import verify_rip


@dataclass(frozen=True, slots=True)
class RipRepair:
    original: RipCheck
    repair: RepairPlan
    recovery: RecoveryRecord


def assess_repair(
    check: RipCheck,
    entry_id: int,
    provider: CTDBProvider,
    mode: FetchMode,
    cancel: CancellationToken,
) -> RipRepair:
    validate_sources(check.plan, cancel)
    if check.audio is None or check.ctdb is None or check.ctdb.database is None:
        raise ValueError("No CTDB repair reference is available")
    entry = next(
        (
            e
            for e in check.ctdb.database.entries
            if e.identifier == entry_id and e.confidence > 0
        ),
        None,
    )
    if entry is None:
        raise ValueError("Choose a confirmed CTDB reference")
    record = provider.recovery(entry, cancel, mode)
    repair = analyze(check.audio, record, cancel)
    if not repair.corrections:
        raise ValueError("This reference does not require any corrections")
    return RipRepair(check, repair, record)


def stage_repair(
    proposal: RipRepair,
    directory: Path,
    accuraterip: AccurateRipProvider,
    ctdb: CTDBProvider,
    mode: FetchMode,
    cancel: CancellationToken,
    progress: Progress,
) -> tuple[tuple[Replacement, ...], RipCheck]:
    original = proposal.original
    validate_sources(original.plan, cancel)
    if original.audio is None:
        raise ValueError("Repair has no complete audio assessment")
    validate_plan(original.audio, proposal.repair, proposal.recovery)
    patch = AudioPatch(proposal.repair)
    files = []
    replacements = []
    for index, file in enumerate(original.plan.files):
        cancel.check()
        progress(f"Repairing {file.source.path.name}", index, len(original.plan.files))
        staged = directory / f"{index:02d}{file.source.path.suffix}"
        write_repaired(file.source, file.start, patch, staged, cancel)
        files.append(
            RipFile(
                FileSource.inspect(staged, cancel),
                file.start,
                file_sha256(staged, cancel),
            )
        )
        replacements.append(Replacement(staged, file.source.path, file.sha256))

    staged_plan = replace(original.plan, files=tuple(files))
    checked = verify_rip(
        staged_plan,
        accuraterip,
        ctdb,
        mode,
        cancel,
        progress,
        ar_snapshot=original.accuraterip,
        ctdb_snapshot=original.ctdb,
    )
    assert checked.audio is not None
    validate_repaired(checked.audio, proposal.repair, proposal.recovery, cancel)
    validate_sources(original.plan, cancel)
    return tuple(replacements), checked
