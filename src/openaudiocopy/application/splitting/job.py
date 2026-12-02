"""Cancellable file splitting; shared PCM transforms, encoders and publication."""

import tempfile
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.jobs.model import OutputFileResult
from openaudiocopy.core.pcm.checksums import PcmDigest
from openaudiocopy.encoding.batch import EncodingBatch
from openaudiocopy.encoding.model import EncodingStatus
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.outputs.audio import publish_wave
from openaudiocopy.outputs.cue import write_cue
from openaudiocopy.outputs.publication import publish_files

from .model import SplitPlan, SplitProgress, SplitResult
from .render import check_source, file_progress, render_file
from .report import save_report


def run_split(
    plan: SplitPlan,
    cancel: CancellationToken,
    progress: Callable[[SplitProgress], None] = lambda _: None,
    *,
    queue: EncodingQueue | None = None,
) -> SplitResult:
    owns_queue = queue is None
    queue = queue or EncodingQueue()
    batch: EncodingBatch | None = None
    outputs = []
    processed = []
    cues = []
    inputs: dict[str, PcmDigest] = {}
    created = False
    status, error = "Completed", ""
    try:
        cancel.check()
        if plan.options.encodings:
            batch = EncodingBatch(plan.encoding, queue, cancel)
        # Validate every complete input before publishing any output. This catches
        # truncation outside the chosen slices as well as decoder integrity errors.
        for source in plan.sources:
            inputs[source.name] = check_source(source, cancel, progress)
        cancel.check()
        plan.directory.parent.mkdir(parents=True, exist_ok=True)
        plan.directory.mkdir()
        created = True
        pcm_directory = plan.directory / ".audio"
        pcm_directory.mkdir()
        with tempfile.TemporaryDirectory(
            prefix=".work-", dir=plan.directory
        ) as temporary:
            staging = Path(temporary)
            for ordinal, item in enumerate(plan.layout.files):
                cancel.check()
                file = item.output
                source_path = (pcm_directory if batch else staging) / f"{ordinal}.pcm"
                if batch:
                    batch.reserve(source_path)
                measured = render_file(
                    plan,
                    item,
                    source_path,
                    staging,
                    cancel,
                    progress,
                    stream=source_path.open("wb") if batch else None,
                )
                processed.append(measured)
                digest = measured.output_digest
                if not plan.options.encodings or plan.options.keep_wave:
                    output, _ = publish_wave(
                        file=file,
                        source=source_path,
                        digest=digest,
                        staging=staging,
                        directory=plan.directory,
                        companions=(),
                        cancel=cancel,
                        write_progress=file_progress(
                            progress, "Writing WAV", file.filename, digest.frames
                        ),
                        check_progress=file_progress(
                            progress, "Checking WAV", file.filename, digest.frames
                        ),
                    )
                    outputs.append(replace(output, processing=measured.processing))
                if batch is not None:
                    batch.submit(
                        file,
                        source_path,
                        digest,
                        cancel,
                        processing=measured.processing,
                    )
                else:
                    source_path.unlink()
            if batch is not None:
                progress(SplitProgress("Encoding and checking outputs"))
                snapshots, encoded_cues = batch.finish(cancel)
                cues.extend(encoded_cues)
                cancel.check()
                failed = [
                    s
                    for s in snapshots
                    if s.status != EncodingStatus.COMPLETE or s.error
                ]
                if failed:
                    raise ValueError(
                        "; ".join(s.error or s.status.value for s in failed)
                    )
            # Kept WAV files share the first preset's sheet.
            if not plan.options.encodings:
                pending = []
                for cue in plan.layout.output.cue_sheets:
                    path = staging / cue.filename
                    write_cue(cue, path, cancel)
                    pending.append((path, plan.directory / cue.filename))
                cues.extend(publish_files(tuple(pending), cancel))
    except JobCancelled:
        status = "Cancelled"
    except Exception as failure:
        status, error = "Failed", str(failure)
    finally:
        if batch is not None:
            if status != "Completed":
                queue.cancel(batch.identifiers)
            snapshots = queue.wait(batch.identifiers, CancellationToken())
            queue.finish_extraction(batch.identifiers)
            for item in snapshots:
                if item.status == EncodingStatus.COMPLETE:
                    request = item.request
                    outputs.append(
                        OutputFileResult(
                            path=request.destination,
                            digest=request.source.digest,
                            track_numbers=request.track_numbers,
                            preset=request.preset.identifier,
                            encoder_version=request.identity.version,
                            encoder_sha256=request.identity.sha256,
                            validation=item.validation,
                            source_filename=request.source_filename,
                            processing=request.source.processing,
                        )
                    )
            batch.cleanup_unsubmitted()
        if owns_queue:
            queue.close()
    result = SplitResult(
        status,
        plan.directory,
        tuple(outputs),
        tuple(processed),
        batch.identifiers if batch else (),
        error,
        tuple(dict.fromkeys(cues)),
    )
    if created:
        try:
            save_report(plan, result, inputs)
        except OSError as failure:
            result = replace(
                result, status="Failed", error=result.error or str(failure)
            )
    progress(SplitProgress(result.status))
    return result
