"""Scan selected files and freeze reviewed metadata and naming changes."""

import os
import unicodedata
from collections.abc import Callable, Mapping
from pathlib import Path

from openaudiocopy.application.conversion.naming import relative_name
from openaudiocopy.audiofiles.tagging.adapter import inspect_tags, prepare_tags
from openaudiocopy.audiofiles.tagging.model import PrefixTags
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.cue.constraints import MAX_CUE_BYTES
from openaudiocopy.core.models.id3 import DEFAULT_ID3, Id3Settings
from openaudiocopy.core.models.naming import NamingSettings
from openaudiocopy.core.tagging.model import TagEdit
from openaudiocopy.outputs.replacement import file_sha256

from .cue import rewrite_cue
from .model import CueChange, FileChange, TaggedFile, TagPlan

type Progress = Callable[[str, int, int], None]

MAX_BATCH_METADATA_BYTES = 128 * 1024 * 1024


def path_key(path: Path) -> str:
    return unicodedata.normalize("NFC", str(path)).casefold()


def regular_file(path: Path) -> Path:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Choose a regular file: {path}")
    return path.resolve(strict=True)


def file_stamp(stat: os.stat_result) -> tuple[int, int, int, int, int]:
    # Reading can update access time without changing either identity or content.
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def scan_files(
    paths: tuple[Path, ...],
    cancel: CancellationToken,
    progress: Progress = lambda *_: None,
) -> tuple[TaggedFile, ...]:
    if not 1 <= len(paths) <= 1000:
        raise ValueError("Choose between 1 and 1,000 files")
    seen = set()
    files = []
    metadata_bytes = 0
    for index, chosen in enumerate(paths):
        cancel.check()
        path = regular_file(chosen)
        before = path.stat()
        identity = (before.st_dev, before.st_ino)
        if identity in seen:
            raise ValueError("The same file was selected more than once")
        seen.add(identity)
        progress(f"Reading tags: {path.name}", index, len(paths))
        metadata = inspect_tags(path)
        metadata_bytes += metadata.byte_count
        if metadata_bytes > MAX_BATCH_METADATA_BYTES:
            raise ValueError(
                "Selected metadata exceeds 128 MiB; choose a smaller batch"
            )
        digest = file_sha256(path, cancel)
        if file_stamp(path.stat()) != file_stamp(before):
            raise ValueError(f"File changed while reading: {path.name}")
        files.append(TaggedFile(path, digest, metadata))
    return tuple(files)


def validate_destinations(
    files: tuple[FileChange, ...], cues: tuple[CueChange, ...]
) -> None:
    originals = {item.original.path: item.original.sha256 for item in files}
    seen = set()
    device = files[0].original.path.stat().st_dev
    for item in files:
        destination = item.destination
        key = path_key(destination)
        if key in seen or any(path_key(cue.path) == key for cue in cues):
            raise ValueError(f"Several files would use the same name: {destination}")
        seen.add(key)
        parent = destination.parent
        while not parent.exists():
            parent = parent.parent
        if not parent.is_dir() or parent.stat().st_dev != device:
            raise ValueError("Keep this batch on one filesystem")
        # Refuse redirected parents as well as a redirected destination.
        if destination != destination.resolve():
            raise ValueError(f"Destination contains a redirected folder: {destination}")
        if destination.parent.exists():
            for existing in destination.parent.iterdir():
                if path_key(existing) != key:
                    continue
                if existing.is_symlink() or existing not in originals:
                    raise ValueError(f"Destination already exists: {existing}")
                if existing != destination:
                    raise ValueError("Case-only renames need an intermediate filename")
        if item.original.path.stat().st_dev != device:
            raise ValueError("Keep this batch on one filesystem")
    for cue in cues:
        if cue.path.stat().st_dev != device:
            raise ValueError("Keep the CUE and audio files on one filesystem")


def prepare_changes(
    files: tuple[TaggedFile, ...],
    edits: Mapping[Path, TagEdit],
    cancel: CancellationToken,
    *,
    naming: NamingSettings | None = None,
    destination: Path | None = None,
    cue_paths: tuple[Path, ...] = (),
    progress: Progress = lambda *_: None,
    id3: Id3Settings = DEFAULT_ID3,
) -> TagPlan:
    if not files:
        raise ValueError("Choose audio files first")
    if destination is not None:
        destination = destination.resolve(strict=True)
        if not destination.is_dir():
            raise ValueError("Choose an existing destination folder")
    changes = []
    warnings = []
    prepared_metadata_bytes = 0
    for index, source in enumerate(files):
        cancel.check()
        progress(f"Preparing changes: {source.path.name}", index, len(files))
        edit = edits.get(source.path, TagEdit())
        target = source.path
        if naming is not None:
            tags = edit.apply(source.metadata.tags)
            name = relative_name(
                source.path,
                tags.values,
                round(source.metadata.duration * 44100),
                naming,
            )
            target = (
                (destination or source.path.parent)
                / name.parent
                / (name.name + source.path.suffix)
            )
        prepared = prepare_tags(source.path, target, source.metadata, edit, id3)
        prepared_metadata_bytes += prepared.byte_count
        if prepared_metadata_bytes > MAX_BATCH_METADATA_BYTES:
            raise ValueError(
                "Prepared metadata exceeds 128 MiB; choose a smaller batch"
            )

        changes.append(FileChange(source, target, prepared))
        warnings.extend(f"{source.path.name}: {w}" for w in source.metadata.warnings)
        warnings.extend(f"{source.path.name}: {w}" for w in prepared.warnings)
        if (
            isinstance(source.metadata, PrefixTags)
            and source.metadata.prefix.startswith(b"ID3\x03")
            and any(len(f.values) > 1 for f in edit.fields)
        ):
            warnings.append(
                f"{source.path.name}: Older ID3v2.3 readers may show only "
                "the first of repeated values."
            )
    names = {change.original.path: change.destination for change in changes}
    cues = []
    for path in cue_paths:
        path = regular_file(path)
        before = path.stat()
        with path.open("rb") as stream:
            data = stream.read(MAX_CUE_BYTES + 1)
        rewritten = rewrite_cue(data, path, names)
        digest = file_sha256(path, cancel)
        if file_stamp(before) != file_stamp(path.stat()):
            raise ValueError(f"CUE changed while reading: {path.name}")
        if rewritten != data:
            cues.append(CueChange(path, digest, rewritten))
    if len({cue.path for cue in cues}) != len(cues):
        raise ValueError("The same CUE sheet was selected twice")
    plan = TagPlan(tuple(changes), tuple(cues), tuple(warnings))
    validate_destinations(plan.files, plan.cues)
    return plan
