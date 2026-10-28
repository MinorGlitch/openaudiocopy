"""Render repaired audio through the same checked outputs as extraction."""

import tempfile
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.processing import ProcessingSink
from openaudiocopy.core.jobs.model import OutputFileResult
from openaudiocopy.core.models.processing import ProcessingResult
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.pcm.checksums import PcmDigest
from openaudiocopy.core.repair.ctdb.patch import AudioPatch
from openaudiocopy.core.repair.ctdb.records import LANES
from openaudiocopy.core.verification.ctdb.accumulator import CTDBAccumulator
from openaudiocopy.encoding.batch import EncodingBatch
from openaudiocopy.encoding.model import EncodingStatus
from openaudiocopy.encoding.planning import extraction_encoding
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.outputs.audio import publish_wave
from openaudiocopy.outputs.cue import write_cue
from openaudiocopy.outputs.pcm import PcmSpool
from openaudiocopy.outputs.repair_audio import blocks

from .repair_model import RepairProposal


def _spool(
    proposal: RepairProposal,
    paths: tuple[Path, ...],
    cancel: CancellationToken,
) -> tuple[tuple[PcmDigest, ProcessingResult | None], ...]:
    context = proposal.context
    disc = context.database.disc
    canonical = SampleRange(
        SampleFramePosition(disc.start_sector * 588),
        SampleFramePosition((disc.start_sector + disc.sectors) * 588),
    )
    audio = CTDBAccumulator(disc)
    patch = AudioPatch(proposal.repair)

    with ExitStack() as stack:
        streams = tuple(stack.enter_context(path.open("wb")) for path in paths)
        targets = tuple(
            ProcessingSink(
                file,
                PcmSpool(stream),
                cancel,
                scratch=stack.enter_context(tempfile.TemporaryFile(dir=paths[0].parent))
                if file.processing.deferred
                else None,
            )
            for file, stream in zip(context.plan.output.files, streams, strict=True)
        )
        for original in blocks(context.source, cancel):
            repaired = patch.apply(original)
            part = repaired.within(canonical)
            if part is not None:
                audio.update(part.start, part.pcm, observed=part.observed)
            for file, target in zip(context.plan.output.files, targets, strict=True):
                for span in file.spans:
                    part = repaired.within(span.source)
                    if part is None:
                        continue
                    expected = (span.file_start + part.start - span.source.start) * 4
                    if target.input_frames * 4 != expected:
                        raise ValueError("Repair output spans are not contiguous")
                    target.write(part.pcm)
        for target in targets:
            target.finish()

    offset = proposal.repair.offset_frames
    if not audio.complete(offset) or audio.crc(offset) != proposal.recovery.entry.crc32:
        raise ValueError("Repaired audio failed CTDB checksum validation")
    count = len(proposal.recovery.planes)
    for lane in range(LANES):
        if lane % 64 == 0:
            cancel.check()
        if audio.column(offset, lane)[:count] != proposal.recovery.column(lane):
            raise ValueError("Repaired audio failed CTDB recovery-signature validation")
    return tuple((target.digest(), target.result) for target in targets)


def render_repair(
    proposal: RepairProposal,
    directory: Path,
    cancel: CancellationToken,
    progress: Callable[[str], None],
    *,
    queue: EncodingQueue | None = None,
    registered: Callable[[str], None] | None = None,
    prepared: Callable[
        [str | None, tuple[OutputFileResult, ...], tuple[Path, ...]], None
    ]
    | None = None,
) -> tuple[tuple[OutputFileResult, ...], tuple[Path, ...]]:
    plan = proposal.context.plan
    directory.mkdir()
    artifacts = directory / ".audio"
    artifacts.mkdir()
    staging = directory / ".work"
    staging.mkdir()
    paths = tuple(artifacts / f"{index}.pcm" for index in range(len(plan.output.files)))
    outputs: list[OutputFileResult] = []
    cues: list[Path] = []
    owns_queue = queue is None
    queue = queue if queue is not None else EncodingQueue(plan.encoding_workers)
    batch = None
    try:
        batch = (
            EncodingBatch(
                extraction_encoding(plan),
                queue,
                cancel,
                directory=directory,
                deferred=True,
                requires_replacement=True,
                owned_workspace=directory.parent,
            )
            if plan.encodings
            else None
        )
        if batch:
            if registered:
                registered(batch.identifier)
            for path in paths:
                batch.reserve(path)
        progress("Checking repaired audio")
        digests = _spool(proposal, paths, cancel)
        for file, source, (digest, processing) in zip(
            plan.output.files, paths, digests, strict=True
        ):
            cancel.check()
            if processing is None or digest.frames != processing.trim.frames:
                raise ValueError(
                    "Repaired output length differs from the extraction plan"
                )
            if not plan.encodings or plan.keep_wave:
                progress(f"Writing and checking {file.filename}")
                output, _ = publish_wave(
                    file=file,
                    source=source,
                    digest=digest,
                    staging=staging,
                    directory=directory,
                    companions=(),
                    cancel=cancel,
                    write_progress=lambda _done: None,
                    check_progress=lambda _done: None,
                )
                outputs.append(replace(output, processing=processing))
                if batch:
                    queue.publications.remember_file(
                        f"repair:{batch.identifier}:wave:{file.filename}",
                        output.path,
                        cancel,
                    )
            if batch is not None:
                batch.submit(file, source, digest, cancel, processing=processing)
            else:
                source.unlink()

        if not plan.encodings or plan.keep_wave:
            for cue in plan.output.cue_sheets:
                target = directory / cue.filename
                write_cue(cue, target, cancel)
                cues.append(target)
                if batch:
                    queue.publications.remember_file(
                        f"repair:{batch.identifier}:cue:{cue.filename}", target, cancel
                    )
        if batch is not None:
            for item in queue.snapshots(batch.identifiers):
                request = item.request
                outputs.append(
                    OutputFileResult(
                        path=request.destination,
                        source_filename=request.source_filename,
                        digest=request.artifact.digest,
                        processing=request.artifact.processing,
                        track_numbers=request.track_numbers,
                        preset=request.preset.identifier,
                        encoder_version=request.identity.version,
                        encoder_sha256=request.identity.sha256,
                    )
                )
                cues.extend(
                    request.destination.parent / cue.filename
                    for cue in request.companions
                )
            record = next(
                item
                for item in queue.store.batches()
                if item.identifier == batch.identifier
            )
            cues.extend(item.destination for item in record.cues)
        if prepared:
            prepared(batch.identifier if batch else None, tuple(outputs), tuple(cues))
        if batch is not None:
            progress("Encoding and checking repaired output")
            snapshots, _ = batch.finish(cancel)
            cancel.check()
            validations = {
                item.request.destination: item.validation for item in snapshots
            }
            outputs = [
                replace(output, validation=validations.get(output.path))
                for output in outputs
            ]
            for item in snapshots:
                if item.status != EncodingStatus.COMPLETE or item.error:
                    raise ValueError(item.error or "Repaired output encoding failed")

    finally:
        if batch:
            queue.finish_extraction(batch.identifiers)
            queue.producer_finished(batch.identifier)
        if owns_queue:
            queue.close()
    return tuple(outputs), tuple(cues)
