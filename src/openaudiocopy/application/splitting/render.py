"""Bounded source validation and one-file rendering through the shared pipeline."""

import tempfile
from collections.abc import Callable
from contextlib import ExitStack
from pathlib import Path
from typing import BinaryIO

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.cue.planning import SplitFile
from openaudiocopy.core.extraction.processing import ProcessingSink
from openaudiocopy.core.models.units import (
    SampleFrameCount,
    SampleFramePosition,
    SampleRange,
)
from openaudiocopy.core.pcm.checksums import PcmChecksums, PcmDigest
from openaudiocopy.outputs.pcm import PcmSpool

from .model import CueSource, FileProcessing, SplitPlan, SplitProgress

Progress = Callable[[SplitProgress], None]


def file_progress(
    progress: Progress, stage: str, filename: str, total: int
) -> Callable[[SampleFrameCount], None]:
    return lambda done: progress(SplitProgress(stage, filename, done, total))


def check_source(
    source: CueSource, cancel: CancellationToken, progress: Progress
) -> PcmDigest:
    digest = PcmChecksums()
    update = file_progress(
        progress, "Checking source", source.name, source.audio.frames
    )
    update(SampleFrameCount(0))

    def inspect(pcm: bytes) -> None:
        digest.update(pcm)
        update(digest.digest().frames)

    whole = SampleRange(
        SampleFramePosition(0), SampleFramePosition(source.audio.frames)
    )
    source.audio.stream((whole,), cancel, inspect)
    return digest.digest()


def render_file(
    plan: SplitPlan,
    item: SplitFile,
    source_path: Path,
    staging: Path,
    cancel: CancellationToken,
    progress: Progress,
    *,
    stream: BinaryIO | None = None,
) -> FileProcessing:
    file = item.output
    with ExitStack() as stack:
        target = PcmSpool(
            stack.enter_context(
                stream if stream is not None else source_path.open("xb")
            )
        )
        scratch = None
        if file.processing.deferred:
            scratch = stack.enter_context(tempfile.TemporaryFile(dir=staging))
        sink = ProcessingSink(file, target, cancel, scratch=scratch)
        update = file_progress(progress, "Splitting", file.filename, file.frames)
        update(SampleFrameCount(0))

        def consume(pcm: bytes) -> None:
            sink.write(pcm)
            update(SampleFrameCount(sink.input_frames))

        for piece in item.pieces:
            audio = next(
                source.audio for source in plan.sources if source.name == piece.filename
            )
            audio.stream((piece.region,), cancel, consume)
        sink.finish(file_progress(progress, "Processing", file.filename, file.frames))
        assert sink.result is not None
        return FileProcessing(
            file.filename, sink.source_digest(), sink.digest(), sink.result
        )
