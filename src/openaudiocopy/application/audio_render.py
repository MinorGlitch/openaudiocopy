"""Render addressed PCM through shared processing and checked output adapters."""

import tempfile
from collections.abc import Callable, Iterable
from contextlib import ExitStack
from dataclasses import dataclass, replace
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.processing import ProcessingSink
from openaudiocopy.core.extraction.samples import PcmBlock
from openaudiocopy.core.jobs.model import OutputFileResult
from openaudiocopy.core.models.processing import ProcessingResult
from openaudiocopy.core.pcm.checksums import PcmDigest
from openaudiocopy.core.planning.plan import ExtractionPlan
from openaudiocopy.encoding.batch import EncodingBatch
from openaudiocopy.encoding.model import EncodingStatus
from openaudiocopy.encoding.planning import extraction_encoding
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.outputs.audio import publish_wave
from openaudiocopy.outputs.cue import write_cue
from openaudiocopy.outputs.extraction_playlists import publish_wave_playlist
from openaudiocopy.outputs.pcm import PcmSpool


@dataclass(frozen=True, slots=True)
class RenderedAudio:
    outputs: tuple[OutputFileResult, ...]
    cue_sheets: tuple[Path, ...] = ()
    playlists: tuple[Path, ...] = ()


def spool_audio(
    plan: ExtractionPlan,
    audio: Iterable[PcmBlock],
    paths: tuple[Path, ...],
    cancel: CancellationToken,
) -> tuple[tuple[PcmDigest, ProcessingResult | None], ...]:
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
            for file, stream in zip(plan.output.files, streams, strict=True)
        )
        for block in audio:
            cancel.check()
            for file, target in zip(plan.output.files, targets, strict=True):
                for span in file.spans:
                    part = block.within(span.source)
                    if part is None:
                        continue
                    expected = span.file_start + part.start - span.source.start
                    if target.input_frames != expected:
                        raise ValueError("Output source spans are not contiguous")
                    target.write(part.pcm)
        for file, target in zip(plan.output.files, targets, strict=True):
            if target.input_frames != file.frames:
                raise ValueError("Output source is incomplete")
            target.finish()
    return tuple((target.digest(), target.result) for target in targets)


def render_outputs(
    plan: ExtractionPlan,
    directory: Path,
    cancel: CancellationToken,
    progress: Callable[[str], None],
    *,
    spool: Callable[
        [tuple[Path, ...], CancellationToken],
        tuple[tuple[PcmDigest, ProcessingResult | None], ...],
    ],
    queue: EncodingQueue | None = None,
    requires_replacement: bool = False,
    registered: Callable[[str], None] | None = None,
    prepared: Callable[[str | None, RenderedAudio], None] | None = None,
) -> RenderedAudio:
    directory.mkdir()
    pcm_directory = directory / ".audio"
    pcm_directory.mkdir()
    staging = directory / ".work"
    staging.mkdir()
    paths = tuple(
        pcm_directory / f"{index}.pcm" for index in range(len(plan.output.files))
    )
    outputs: list[OutputFileResult] = []
    cues: list[Path] = []
    playlists: list[Path] = []
    encoding = extraction_encoding(plan)
    owns_queue = queue is None
    queue = queue if queue is not None else EncodingQueue(plan.encoding_workers)
    batch = None
    try:
        batch = (
            EncodingBatch(
                encoding,
                queue,
                cancel,
                directory=directory,
                deferred=True,
                requires_replacement=requires_replacement,
                owned_workspace=directory.parent if requires_replacement else None,
            )
            if plan.encodings
            else None
        )
        if batch:
            if registered:
                registered(batch.identifier)
            for path in paths:
                batch.reserve(path)
        progress("Preparing output audio")
        digests = spool(paths, cancel)
        for file, source, (digest, processing) in zip(
            plan.output.files, paths, digests, strict=True
        ):
            cancel.check()
            if processing is None or digest.frames != processing.trim.frames:
                raise ValueError("Output length differs from the extraction plan")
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
            playlists.extend(
                publish_wave_playlist(
                    encoding, tuple(outputs), directory, staging, cancel
                )
            )
            if batch:
                for path in playlists:
                    queue.publications.remember_file(
                        f"repair:{batch.identifier}:playlist:{path.name}", path, cancel
                    )
        if batch is not None:
            for item in queue.snapshots(batch.identifiers):
                request = item.request
                outputs.append(
                    OutputFileResult(
                        path=request.destination,
                        source_filename=request.source_filename,
                        digest=request.source.digest,
                        processing=request.source.processing,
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
            playlists.extend(batch.playlist_destinations)
        if prepared:
            prepared(
                batch.identifier if batch else None,
                RenderedAudio(
                    outputs=tuple(outputs),
                    cue_sheets=tuple(dict.fromkeys(cues)),
                    playlists=tuple(dict.fromkeys(playlists)),
                ),
            )
        if batch is not None:
            progress("Encoding and checking output")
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
                    raise ValueError(item.error or "Output encoding failed")
            if set(batch.playlist_paths) != set(batch.playlist_destinations):
                raise ValueError("Output playlists did not finish publication")

    finally:
        if batch:
            queue.finish_extraction(batch.identifiers)
            queue.producer_finished(batch.identifier)
        if owns_queue:
            queue.close()
    return RenderedAudio(
        outputs=tuple(outputs),
        cue_sheets=tuple(dict.fromkeys(cues)),
        playlists=tuple(dict.fromkeys(playlists)),
    )
