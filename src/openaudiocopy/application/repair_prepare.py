"""Freeze inputs and assess a selected database reference before offering repair."""

from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, JobResult
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.planning.plan import ExtractionPlan
from openaudiocopy.core.repair.ctdb.analysis import analyze
from openaudiocopy.core.repair.ctdb.records import MAX_RECOVERY_BYTES, parse_recovery
from openaudiocopy.core.verification.ctdb.accumulator import CTDBAccumulator
from openaudiocopy.core.verification.ctdb.disc import disc_geometry
from openaudiocopy.core.verification.ctdb.records import (
    MAX_DATABASE_BYTES,
    parse_database,
)
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.outputs.repair_audio import blocks
from openaudiocopy.outputs.replacement import file_sha256

from .repair_model import RepairContext, RepairProposal


def prepare_repair(
    plan: ExtractionPlan,
    result: JobResult,
    provider: CTDBProvider,
    mode: FetchMode,
    cancel: CancellationToken,
) -> RepairContext:
    if result.phase != JobPhase.COMPLETED or result.repair_audio is None:
        raise ValueError(
            "This extraction has no complete audio available for CTDB repair"
        )
    if result.job_id != plan.job_id or result.directory != plan.output_directory:
        raise ValueError("Repair request belongs to another extraction")
    disc = disc_geometry(plan.layout)
    if plan.ctdb_file is not None:
        with plan.ctdb_file.open("rb") as stream:
            database = parse_database(stream.read(MAX_DATABASE_BYTES + 1), disc)
    else:
        snapshot = provider.lookup(disc, cancel, mode)
        if snapshot.database is None:
            raise ValueError(snapshot.detail)
        database = snapshot.database
    if not database.entries:
        raise ValueError("CTDB has no recovery reference for this disc")

    audio = CTDBAccumulator(disc)
    extent = SampleRange(
        SampleFramePosition(disc.start_sector * 588),
        SampleFramePosition((disc.start_sector + disc.sectors) * 588),
    )
    for block in blocks(result.repair_audio, cancel):
        canonical = block.within(extent)
        if canonical is not None:
            audio.update(canonical.start, canonical.pcm, observed=canonical.observed)
    paths = tuple(item.path for item in result.outputs) + result.cue_sheets
    if not paths or any(
        not path.is_relative_to(plan.output_directory) for path in paths
    ):
        raise ValueError(
            "Repair output set is incomplete or outside its extraction folder"
        )
    paths += (plan.output_directory / plan.manifest_filename,)
    if result.log_path is not None:
        paths += (result.log_path,)
    hashes = tuple((path, file_sha256(path, cancel)) for path in dict.fromkeys(paths))
    return RepairContext(plan, result, result.repair_audio, audio, database, hashes)


def assess_repair(
    context: RepairContext,
    entry_id: int,
    provider: CTDBProvider,
    mode: FetchMode,
    cancel: CancellationToken,
    *,
    recovery_file: Path | None = None,
) -> RepairProposal:
    entry = next(
        (item for item in context.database.entries if item.identifier == entry_id), None
    )
    if entry is None or entry.confidence <= 0:
        raise ValueError("Choose a confirmed CTDB recovery reference")
    if recovery_file is None:
        recovery = provider.recovery(entry, cancel, mode)
    else:
        with recovery_file.open("rb") as stream:
            recovery = parse_recovery(stream.read(MAX_RECOVERY_BYTES + 1), entry)
    return RepairProposal(context, analyze(context.audio, recovery, cancel), recovery)
