"""Recover candidate audio without rewriting a failed optical read as success."""

import shutil
import tempfile
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from openaudiocopy.application.audio_render import render_outputs, spool_audio
from openaudiocopy.application.repair_render import render_repair
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import AudioDrive
from openaudiocopy.core.jobs.model import JobPhase, JobResult
from openaudiocopy.core.models.database_recovery import CollectedRead, DatabaseRecovery
from openaudiocopy.core.planning.plan import ExtractionPlan
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.outputs.repair_audio import blocks
from openaudiocopy.outputs.saved_audio import SavedAudioStore

from .candidates import collect_candidates, refine_candidates
from .verification import check_candidate


def recover_candidate(
    plan: ExtractionPlan,
    previous: JobResult,
    drive: AudioDrive,
    cancel: CancellationToken,
    progress: Callable[[str], None],
    *,
    accuraterip: AccurateRipProvider | None,
    ctdb: CTDBProvider | None,
    mode: FetchMode,
    saved_store: SavedAudioStore,
    checkpoint: Callable[[JobResult], None],
    working_directory: Path,
) -> JobResult:
    if (
        previous.saved_audio is None
        or previous.phase == JobPhase.COMPLETED
        or any(item.completed for item in previous.database_recovery)
        or not plan.operation.writes_audio
        or previous.job_id != plan.job_id
        or previous.directory != plan.output_directory
    ):
        raise ValueError("This extraction has no unfinished audio to recover")
    store = saved_store
    staging = Path(
        tempfile.mkdtemp(prefix=".database-recovery-", dir=working_directory)
    )
    original_read = previous.before_database_recovery or replace(
        previous, saved_audio=None, repair_audio=None
    )
    result = previous
    record = DatabaseRecovery("Checking", "Collecting audio")

    def collected(read: CollectedRead) -> None:
        nonlocal record
        record = replace(
            record,
            reads=tuple(r for r in record.reads if r.track != read.track) + (read,),
        )
        checkpoint(
            replace(
                previous,
                saved_audio=store.snapshot(),
                database_recovery=(*previous.database_recovery, record),
                before_database_recovery=original_read,
            )
        )

    try:
        candidate = collect_candidates(
            plan,
            previous,
            drive,
            store,
            staging,
            cancel,
            progress,
            collected,
            checkpoints=True,
        )
        record = replace(
            record,
            source_sha256=candidate.source.sha256,
            uncertain=candidate.uncertain,
            reads=candidate.reads,
        )
        progress("Checking database recovery")
        try:
            checked = check_candidate(
                plan, previous, candidate, accuraterip, ctdb, mode, cancel
            )
        except ValueError:
            # A representative may already be correct even when a bit majority
            # is wrong. Preserve every verified initial result. Only a refused
            # candidate gets one deterministic refinement from placed originals.
            refinement_directory = staging / "refinement"
            refinement_directory.mkdir()
            refined = refine_candidates(
                plan,
                candidate,
                store,
                refinement_directory,
                cancel,
                progress,
                collected,
            )
            unchanged = refined.source.sha256 == candidate.source.sha256
            candidate = replace(
                refined,
                reads=record.reads,
                warnings=tuple(dict.fromkeys((*candidate.warnings, *refined.warnings))),
            )
            record = replace(
                record,
                source_sha256=candidate.source.sha256,
                uncertain=candidate.uncertain,
            )
            if unchanged:
                raise
            checked = check_candidate(
                plan, previous, candidate, accuraterip, ctdb, mode, cancel
            )
        output_directory = staging / "outputs"
        if checked.repair is not None:
            rendered = render_repair(checked.repair, output_directory, cancel, progress)
        else:
            rendered = render_outputs(
                plan,
                output_directory,
                cancel,
                progress,
                spool=lambda paths, token: spool_audio(
                    plan, blocks(candidate.source, token), paths, token
                ),
            )
        record = replace(
            record,
            status="Completed",
            detail="Output validated; original Test and Copy results are unchanged.",
            method=checked.method,
            checked=checked.coverage,
            accuraterip=checked.accuraterip,
            repair=checked.repair.repair if checked.repair else None,
        )
        staged = replace(
            previous,
            directory=output_directory,
            tracks=tuple(replace(track, output=None) for track in previous.tracks),
            outputs=rendered.outputs,
            cue_sheets=rendered.cue_sheets,
            playlists=rendered.playlists,
            encodings=(),
            repair_audio=None,
            saved_audio=store.snapshot(),
            database_recovery=(*previous.database_recovery, record),
            before_database_recovery=original_read,
            warnings=(*previous.warnings, *candidate.warnings),
        )
        return staged
    except JobCancelled:
        record = replace(
            record, status="Cancelled", detail="Database recovery cancelled"
        )
    except Exception as error:
        record = replace(record, status="Failed", detail=str(error))

    result = replace(
        previous,
        saved_audio=store.snapshot(),
        database_recovery=(*previous.database_recovery, record),
        before_database_recovery=original_read,
    )
    try:
        shutil.rmtree(staging)
    except OSError as error:
        result = replace(
            result,
            warnings=(
                *result.warnings,
                f"Could not remove database recovery folder: {error}",
            ),
        )
    return result
