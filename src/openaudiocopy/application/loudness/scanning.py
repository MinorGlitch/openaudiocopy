"""Scan final decoded audio and combine explicitly selected album members."""

from contextlib import closing, nullcontext
from dataclasses import dataclass
from pathlib import Path

from openaudiocopy.audiofiles.loudness import Progress, ScannedFile, scan_file
from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.loudness.model import MAX_BLOCK_BYTES, Loudness, album_loudness
from openaudiocopy.outputs.replacement import file_sha256

from .cache import ScanCache


@dataclass(frozen=True, slots=True)
class ScanResult:
    files: tuple[ScannedFile, ...]
    album: Loudness | None


def scan_files(
    paths: tuple[Path, ...],
    cancel: CancellationToken,
    *,
    album: bool,
    progress: Progress = lambda *_: None,
    cache_path: Path | None = None,
) -> ScanResult:
    if not paths or len(paths) > 1000:
        raise ValueError("Choose between 1 and 1,000 audio files")
    paths = tuple(path.resolve(strict=True) for path in paths)
    if len(set(paths)) != len(paths):
        raise ValueError("An album cannot contain the same file twice")
    measured_list = []
    block_bytes = 0
    manager = closing(ScanCache(cache_path)) if cache_path else nullcontext(None)
    with manager as cache:
        for path in paths:
            source = FileSource.inspect(path, cancel)
            digest = file_sha256(path, cancel)
            source.check_identity()
            saved = cache.get(digest) if cache else None
            if saved is not None and saved.frames == source.frames:
                item = ScannedFile(path, digest, saved)
                progress(path.name, source.frames, source.frames)
            else:
                item = scan_file(path, cancel, progress)
                if cache:
                    cache.put(item.sha256, item.measurement)
            block_bytes += len(item.measurement.energies)
            if block_bytes > MAX_BLOCK_BYTES:
                raise ValueError("Batch loudness measurements exceed the 128 MiB limit")
            measured_list.append(item)
    measured = tuple(measured_list)
    cancel.check()
    combined = album_loudness(tuple(f.measurement for f in measured)) if album else None
    return ScanResult(measured, combined)
