"""Validate, render, then replace one output set with rollback on failure."""

import json
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import OutputFileResult
from openaudiocopy.core.verification.ctdb.disc import STRIDE_FRAMES
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.encoding.repair_records import RepairRecords
from openaudiocopy.encoding.replacement import ReplacementJournal
from openaudiocopy.outputs.log_checksum import append_checksum
from openaudiocopy.outputs.logfile import decode_report, extend_report, report_bytes
from openaudiocopy.outputs.repair_audio import discard_repair_audio
from openaudiocopy.outputs.replacement import (
    Replacement,
    RollbackError,
    replace_outputs,
)
from openaudiocopy.outputs.report import result_text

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
    repair = proposal.repair
    entry = proposal.recovery.entry
    disc = context.database.disc
    first_word = (disc.start_sector * 588 + STRIDE_FRAMES + repair.offset_frames) * 2
    last_word = (disc.start_sector * 588 + disc.window_end + repair.offset_frames) * 2
    if (
        repair.entry_id != entry.identifier
        or repair.confidence != entry.confidence
        or repair.recovery_sha256 != proposal.recovery.source_sha256
        or repair.repaired_crc32 != entry.crc32
        or repair.original_crc32 != context.audio.crc(repair.offset_frames)
        or any(
            not first_word <= change.word < last_word for change in repair.corrections
        )
    ):
        raise ValueError("Repair proposal differs from its validated reference")
    destination = context.plan.output_directory
    staging = Path(tempfile.mkdtemp(prefix=".repair-stage-", dir=destination))
    preserve_staging = False
    committed = False
    warnings: list[str] = []
    output_directory = staging / "outputs"
    outputs: tuple[OutputFileResult, ...] = ()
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
        staged_outputs: tuple[OutputFileResult, ...],
        staged_cues: tuple[Path, ...],
    ) -> None:
        nonlocal combined_log, replacements, batch_id
        batch_id = identifier
        outputs = tuple(
            replace(item, path=destination / item.path.relative_to(output_directory))
            for item in staged_outputs
        )
        paths = tuple(item.path for item in staged_outputs) + staged_cues
        expected = dict(context.file_hashes)
        replacements = [
            Replacement(
                path,
                destination / path.relative_to(output_directory),
                expected[destination / path.relative_to(output_directory)],
            )
            for path in paths
        ]
        original_paths = {item.path for item in context.original.outputs} | set(
            context.original.cue_sheets
        )
        if {item.destination for item in replacements} != original_paths:
            raise ValueError("Repair did not reproduce the original output set")

        report, text = repair_report(proposal, outputs, prepared=True)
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
        manifest = destination / context.plan.manifest_filename
        data = json.loads(manifest.read_text(encoding="utf-8"))
        data["repair"] = report
        staged_manifest = staging / "job.json"
        write_repair_report(staged_manifest, data)
        replacements.extend(
            (
                Replacement(
                    staged_report, destination / context.plan.repair_filename, None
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
                    output_tasks=tuple(
                        tasks[item.path] if item.preset is not None else None
                        for item in staged_outputs
                    ),
                ),
            )

    try:
        staged_outputs, _ = render_repair(
            proposal,
            output_directory,
            cancel,
            progress,
            queue=queue,
            registered=registered,
            prepared=prepared,
        )
        outputs = tuple(
            replace(item, path=destination / item.path.relative_to(output_directory))
            for item in staged_outputs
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
    try:
        discard_repair_audio(context.source)
    except OSError as error:
        warnings.append(f"Repair completed; temporary source cleanup failed: {error}")
    return RepairOutcome(
        report_path=destination / context.plan.repair_filename,
        log_path=context.original.log_path,
        log_text=decode_report(combined_log),
        outputs=outputs,
        corrected_frames=len(
            {change.word // 2 for change in proposal.repair.corrections}
        ),
        warnings=tuple(warnings),
    )
