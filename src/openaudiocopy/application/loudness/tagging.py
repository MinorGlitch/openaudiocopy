"""Use the ordinary reviewed tag writer; a scan never changes its input files."""

from pathlib import Path

from openaudiocopy.application.tagging.model import TagPlan
from openaudiocopy.application.tagging.prepare import prepare_changes, scan_files
from openaudiocopy.audiofiles.loudness import tag_changes
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.loudness.tags import removal
from openaudiocopy.core.models.formats import format_for_path
from openaudiocopy.core.models.id3 import DEFAULT_ID3, Id3Settings
from openaudiocopy.outputs.replacement import file_sha256

from .scanning import Progress, ScanResult


def prepare_gain_tags(
    result: ScanResult,
    cancel: CancellationToken,
    progress: Progress = lambda *_: None,
    id3: Id3Settings = DEFAULT_ID3,
) -> TagPlan:
    for file in result.files:
        if file_sha256(file.path, cancel) != file.sha256:
            raise ValueError(f"File changed since loudness scan: {file.path.name}")
    eligible = tuple(f for f in result.files if format_for_path(f.path).tags)
    if not eligible:
        raise ValueError("Choose a format that supports loudness tags")
    originals = scan_files(tuple(f.path for f in eligible), cancel, progress)
    for original, measured in zip(originals, eligible, strict=True):
        if original.sha256 != measured.sha256:
            raise ValueError(f"File changed since loudness scan: {original.path.name}")
    return prepare_changes(
        originals,
        {
            file.path: tag_changes(file.path, file.measurement, result.album)
            for file in eligible
        },
        cancel,
        progress=progress,
        id3=id3,
    )


def prepare_removal(
    paths: tuple[Path, ...],
    cancel: CancellationToken,
    id3: Id3Settings = DEFAULT_ID3,
) -> TagPlan:
    originals = scan_files(paths, cancel)
    return prepare_changes(
        originals, {f.path: removal() for f in originals}, cancel, id3=id3
    )
