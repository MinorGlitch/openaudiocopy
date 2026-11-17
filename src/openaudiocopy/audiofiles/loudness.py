"""Scan final decoded audio; combine only explicitly selected album members."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.loudness.model import Loudness
from openaudiocopy.core.loudness.scanner import LoudnessScanner
from openaudiocopy.core.loudness.tags import gain_edit, r128_gain_edit
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.pcm.emphasis import EmphasisProcessor
from openaudiocopy.core.tagging.model import TagEdit
from openaudiocopy.outputs.replacement import file_sha256

Progress = Callable[[str, int, int], None]


def tag_changes(path: Path, track: Loudness, album: Loudness | None = None) -> TagEdit:
    if path.suffix.lower() == ".opus":
        return r128_gain_edit(track, album)
    return gain_edit(track, album)


@dataclass(frozen=True, slots=True)
class ScannedFile:
    path: Path
    sha256: str
    measurement: Loudness


def scan_file(
    path: Path,
    cancel: CancellationToken,
    progress: Progress = lambda *_: None,
) -> ScannedFile:
    source = FileSource.inspect(path, cancel)
    digest = file_sha256(source.path, cancel)
    source.check_identity()
    scanner = LoudnessScanner()
    correction = EmphasisProcessor(
        source.emphasis_regions(cancel),
        source.frames,
        cancel,
    )
    done = 0

    def consume(pcm: bytes) -> None:
        nonlocal done
        cancel.check()
        scanner.update(correction.process(pcm))
        done += len(pcm) // 4
        progress(source.path.name, done, source.frames)

    # Decode one complete stream. Splitting this into playback ranges disables
    # FLAC's stream MD5 and can hide samples beyond the declared total.
    source.stream(
        (SampleRange(SampleFramePosition(0), SampleFramePosition(source.frames)),),
        cancel,
        consume,
    )
    correction.finish()
    if done != source.frames:
        raise ValueError("Loudness scan did not read the complete file")
    cancel.check()
    return ScannedFile(source.path, digest, scanner.result())
