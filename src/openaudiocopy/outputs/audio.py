"""Shared validated WAV and companion-CUE publication for extraction and repair."""

from collections.abc import Callable
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import OutputFileResult
from openaudiocopy.core.models.output import AudioFile, CueSheet
from openaudiocopy.core.models.units import SampleFrameCount
from openaudiocopy.core.pcm.checksums import PcmDigest

from .cue import write_cue
from .publication import publish_files
from .wave import check_wave, write_wave


def publish_wave(
    file: AudioFile,
    source: Path,
    digest: PcmDigest,
    staging: Path,
    directory: Path,
    companions: tuple[CueSheet, ...],
    cancel: CancellationToken,
    write_progress: Callable[[SampleFrameCount], None],
    check_progress: Callable[[SampleFrameCount], None],
) -> tuple[OutputFileResult, tuple[Path, ...]]:
    staged = staging / file.filename
    write_progress(SampleFrameCount(0))
    write_wave(source, staged, digest, cancel, write_progress)
    check_progress(SampleFrameCount(0))
    check_wave(staged, digest, cancel, check_progress)

    pending = [(staged, directory / file.filename)]
    for cue in companions:
        staged_cue = staging / cue.filename
        write_cue(cue, staged_cue, cancel)
        pending.append((staged_cue, directory / cue.filename))
    published = publish_files(tuple(pending), cancel)
    return (
        OutputFileResult(
            path=published[0],
            source_filename=file.filename,
            digest=digest,
            track_numbers=tuple(span.track_number for span in file.spans),
        ),
        published[1:],
    )
