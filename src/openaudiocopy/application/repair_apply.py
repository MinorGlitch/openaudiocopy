"""Validate, render, then replace one output set with rollback on failure."""

import shutil
import tempfile
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import OutputFileResult
from openaudiocopy.core.repair.ctdb.validation import validate_plan
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.encoding.repair_records import RepairRecords
from openaudiocopy.outputs.log_checksum import append_checksum
from openaudiocopy.outputs.logfile import decode_report, extend_report, report_bytes
from openaudiocopy.outputs.manifest import album_manifest_bytes, album_rip, album_rips
from openaudiocopy.outputs.repair_audio import discard_repair_audio
from openaudiocopy.outputs.replacement import (
    Replacement,
    ReplacementJournal,
    RollbackError,
    replace_outputs,
)
from openaudiocopy.outputs.report import result_text

from .audio_render import RenderedAudio
from .repair_model import RepairOutcome, RepairProposal
from .repair_render import render_repair
from .repair_report import repair_report, write_repair_report


def apply_repair(
    proposal: RepairProposal,
    cancel: CancellationToken,
    progress: Callable[[str], None] = lambda _message: None,
    *,
    queue: EncodingQueue | None = None,
) -> RepairOutcome:
    context = proposal.context
    if not proposal.repair.corrections:
        raise ValueError("This reference does not require an audio repair")
    validate_plan(context.audio, proposal.repair, proposal.recovery)
    # Rendered files are mapped from the render's root to the chosen output
    # folder, whose album folder holds the staging.
    destination = context.plan.destination
    staging = Path(
        tempfile.mkdtemp(prefix=".repair-stage-", dir=context.plan.output_directory)
    )
    preserve_staging = False
    committed = False
    warnings: list[str] = []
    render_root = staging / "outputs"
    outputs: tuple[OutputFileResult, ...] = ()
    cues: tuple[Path, ...] = ()
    playlists: tuple[Path, ...] = ()
    combined_log = b""
    batch_id: str | None = None
    replacements: list[Replacement] = []
    owns_queue = queue is None
    queue = queue if queue is not None else EncodingQueue(context.plan.encoding_workers)

    def registered(identifier: str) -> None:
        nonlocal batch_id
        batch_id = identifier

    def prepared(
        identifier: str | None,
        rendered: RenderedAudio,
    ) -> None:
        nonlocal combined_log, replacements, batch_id, cues, playlists
        batch_id = identifier
        outputs = tuple(
            replace(item, path=destination / item.path.relative_to(render_root))
            for item in rendered.outputs
        )
        cues = tuple(
            destination / path.relative_to(render_root) for path in rendered.cue_sheets
        )
        playlists = tuple(
            destination / path.relative_to(render_root) for path in rendered.playlists
        )
        paths = (
            tuple(item.path for item in rendered.outputs)
            + rendered.cue_sheets
            + rendered.playlists
        )
        expected = dict(context.file_hashes)
        replacements = [
            Replacement(
                path,
                destination / path.relative_to(render_root),
                expected[destination / path.relative_to(render_root)],
            )
            for path in paths
        ]
        original_paths = (
            {item.path for item in context.original.outputs}
            | set(context.original.cue_sheets)
            | set(context.original.playlists)
        )
        if {item.destination for item in replacements} != original_paths:
            raise ValueError("Repair did not reproduce the original output set")

        report, text = repair_report(
            proposal, outputs, prepared=True, cue_sheets=cues, playlists=playlists
        )
        if context.original.details is None or context.original.details.report_checksum:
            text = append_checksum(text)
        staged_report = staging / "repair.json"
        write_repair_report(staged_report, report)
        log_path = context.original.log_path
        original_log = (
            log_path.read_bytes()
            if log_path is not None
            else report_bytes(result_text(context.original))
        )
        combined_log = extend_report(original_log, text, separate=True)
        if log_path is not None:
            staged_log = staging / "repaired.log"
            staged_log.write_bytes(combined_log)
            replacements.append(Replacement(staged_log, log_path, expected[log_path]))
        # Every other log takes the same repair outcome once, however many
        # presets' reports it holds.
        other_logs = tuple(
            path
            for path in dict.fromkeys(log.path for log in context.original.preset_logs)
            if path != log_path
        )
        for index, path in enumerate(other_logs):
            staged_log = staging / f"repaired-{index}.log"
            staged_log.write_bytes(
                extend_report(path.read_bytes(), text, separate=True)
            )
            replacements.append(Replacement(staged_log, path, expected[path]))
        manifest = context.plan.output_directory / context.plan.manifest_filename
        rips = album_rips(manifest.read_bytes())
        album_rip(rips, context.plan.job_id)["repair"] = report
        staged_manifest = staging / "job.json"
        staged_manifest.write_bytes(album_manifest_bytes(rips))
        replacements.extend(
            (
                Replacement(
                    staged_report,
                    context.plan.output_directory / context.plan.repair_filename,
                    None,
                ),
                Replacement(staged_manifest, manifest, expected[manifest]),
            )
        )

        if batch_id is not None:
            tasks = {
                item.request.destination: item.identifier
                for item in queue.snapshots()
                if item.request.batch_id == batch_id
            }
            ReplacementJournal(queue.store).register(
                batch_id,
                tuple(replacements),
                staging,
                context.source.path,
                records=RepairRecords(
                    report=staged_report,
                    manifest=staged_manifest,
                    job_id=context.plan.job_id,
                    output_tasks=tuple(
                        tasks[item.path] if item.preset is not None else None
                        for item in rendered.outputs
                    ),
                ),
            )

    try:
        rendered = render_repair(
            proposal,
            render_root,
            cancel,
            progress,
            queue=queue,
            registered=registered,
            prepared=prepared,
        )
        outputs = tuple(
            replace(item, path=destination / item.path.relative_to(render_root))
            for item in rendered.outputs
        )
        progress("Replacing output files")
        if batch_id is None:
            replace_outputs(tuple(replacements), staging, cancel)
        else:
            queue.complete_batch(batch_id, cancel)
        committed = True
    except RollbackError:
        preserve_staging = True
        raise
    finally:
        if batch_id is not None:
            preserve_staging = True
            if not committed and owns_queue:
                queue.discard_batch(batch_id)
        if owns_queue:
            queue.close()
        if not preserve_staging and staging.exists():
            try:
                shutil.rmtree(staging)
            except OSError as error:
                if not committed:
                    raise
                warnings.append(
                    f"Repair completed; temporary files could not be removed: {error}"
                )
    retained_audio = None
    try:
        discard_repair_audio(context.source)
    except OSError as error:
        if context.source.path.exists() or context.source.path.is_symlink():
            retained_audio = context.source
        warnings.append(f"Repair completed; temporary source cleanup failed: {error}")
    return RepairOutcome(
        report_path=context.plan.output_directory / context.plan.repair_filename,
        log_path=context.original.log_path,
        log_text=decode_report(combined_log),
        outputs=outputs,
        corrected_frames=len(
            {change.word // 2 for change in proposal.repair.corrections}
        ),
        warnings=tuple(warnings),
        retained_audio=retained_audio,
        cue_sheets=cues,
        playlists=playlists,
    )
