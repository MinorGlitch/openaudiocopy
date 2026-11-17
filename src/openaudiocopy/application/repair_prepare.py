"""Freeze inputs and assess a selected database reference before offering repair."""

from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.conflicts import ReadConflicts
from openaudiocopy.core.jobs.model import JobPhase, JobResult
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.units import (
    SampleFrameOffset,
    SampleFramePosition,
    SampleRange,
)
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
        program_block = block.within(extent)
        if program_block is not None:
            audio.update(
                program_block.start, program_block.pcm, observed=program_block.observed
            )
    paths = (
        tuple(item.path for item in result.outputs)
        + result.cue_sheets
        + result.playlists
    )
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
    conflicts = ReadConflicts()
    precise = ReadConflicts()
    correction = SampleFrameOffset(-plan.settings.read_offset_frames)
    requested = {track.source.number: plan.read_range(track) for track in plan.tracks}
    for track in result.tracks:
        copied = track.pass_result(ReadPass.COPY)
        if copied is None:
            continue
        reports = [copied.recovery]
        reports.extend(
            read.recovery
            for attempt in result.database_recovery
            for read in attempt.reads
            if read.track == track.number
        )
        wanted = requested[track.number]
        for report in reports:
            for ranges, positioned in (
                (report.conflicting_read_ranges, True),
                (report.conflicting_order_ranges, False),
            ):
                for raw in ranges:
                    corrected = raw.shifted(correction)
                    first = max(corrected.start, wanted.start, extent.start)
                    last = min(corrected.end, wanted.end, extent.end)
                    if first < last:
                        interval = (SampleRange(first, last),)
                        conflicts.include(interval)
                        if positioned:
                            precise.include(interval)
    return RepairContext(
        plan=plan,
        original=result,
        source=result.repair_audio,
        audio=audio,
        database=database,
        file_hashes=hashes,
        erasures=tuple(precise.ranges),
        uncertain=tuple(conflicts.ranges),
    )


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
    repair = analyze(
        context.audio,
        recovery,
        cancel,
        erasures=context.erasures,
        uncertain=context.uncertain,
    )
    return RepairProposal(context, repair, recovery)
