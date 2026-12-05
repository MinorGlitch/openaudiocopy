"""Prepare checked PCM on disk before a native writer acquires a recorder."""

import hashlib
import shutil
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import mkdtemp
from typing import BinaryIO

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.offsets import burn_delay
from openaudiocopy.core.writing.devices import (
    DroppedEdgeFrames,
    PreparedDisc,
    Progress,
    WriteProgress,
    WriteStage,
)
from openaudiocopy.core.writing.model import FIRST_SESSION, SessionStart, plan_disc
from openaudiocopy.outputs.replacement import file_sha256

from .project import OpenProject
from .sources import DiscSource

BLOCK_BYTES = 65536
MAX_WORKING_BYTES = 8 * 1024**3
PREFIX_BYTES = 150 * 588 * 4


def _decode_source(
    source: DiscSource,
    target: Path,
    cancel: CancellationToken,
    progress: Progress,
) -> None:
    received = 0
    with target.open("xb") as output:

        def consume(block: bytes) -> None:
            nonlocal received
            cancel.check()
            if len(block) % 4:
                raise ValueError("The decoder returned a partial audio frame")
            received += len(block) // 4
            if received > source.frames:
                raise ValueError("The decoder exceeded the expected audio length")
            output.write(block)
            progress(WriteProgress(WriteStage.PREPARING, received, source.frames))

        source.decode(cancel, consume)
    if received != source.frames:
        raise ValueError("The source did not decode to its complete length")


@contextmanager
def prepare_disc(
    opened: OpenProject,
    cancel: CancellationToken,
    progress: Progress,
    *,
    directory: Path,
    write_offset: int = 0,
    warning: Callable[[str], None] = lambda _: None,
    session: SessionStart = FIRST_SESSION,
) -> Iterator[PreparedDisc]:
    plan = plan_disc(opened.project, session)
    if type(write_offset) is not int or abs(write_offset) > 999999:
        raise ValueError("Invalid writing sample offset")
    sources = {source.name: source for source in opened.sources}
    required = {p.source for t in plan.tracks for p in t.audio if p.source is not None}
    if not required.issubset(sources):
        raise ValueError("A disc audio source is missing")
    size = plan.frames * 4 * (2 if write_offset else 1)
    size += sum(sources[name].frames * 4 for name in required)
    if size > MAX_WORKING_BYTES:
        raise ValueError("The project exceeds the working storage limit")
    directory.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(directory).free < size + 64 * 1024**2:
        raise ValueError("There is not enough free space to prepare this disc")

    root = Path(mkdtemp(prefix="oac-write-", dir=directory))
    try:
        decoded = {}
        for number, name in enumerate(sorted(required)):
            target = root / f"source-{number}.pcm"
            _decode_source(sources[name], target, cancel, progress)
            decoded[name] = target

        image = root / "disc.pcm"
        digest = hashlib.sha256()
        with image.open("xb") as output:
            for track in plan.tracks:
                for piece in track.audio:
                    remaining = piece.frames * 4
                    if piece.source is None:
                        while remaining:
                            cancel.check()
                            block = bytes(min(remaining, BLOCK_BYTES))
                            output.write(block)
                            digest.update(block)
                            remaining -= len(block)
                    else:
                        source = sources[piece.source]
                        if piece.start + piece.frames > source.frames:
                            raise ValueError("A track extends outside its source")
                        with decoded[piece.source].open("rb") as stream:
                            stream.seek(piece.start * 4)
                            while remaining:
                                cancel.check()
                                block = stream.read(min(remaining, BLOCK_BYTES))
                                if not block:
                                    raise ValueError(
                                        "Prepared source audio is truncated"
                                    )
                                output.write(block)
                                digest.update(block)
                                remaining -= len(block)
                progress(
                    WriteProgress(
                        WriteStage.PREPARING,
                        track.number,
                        len(plan.tracks),
                        track.number,
                    )
                )
        if image.stat().st_size != plan.frames * 4:
            raise ValueError("The prepared disc has an incorrect audio length")
        for source in sources.values():
            source.audio.check_identity()
        written = image
        written_hash = digest.hexdigest()
        dropped = DroppedEdgeFrames()
        if write_offset:
            written = root / "corrected.pcm"
            # The write offset is where the writer puts the audio; the burn
            # cancels it (see core.offsets).
            dropped = _shift(
                image,
                written,
                burn_delay(write_offset),
                cancel,
                silent_prefix=not plan.project.prefix,
            )
            written_hash = file_sha256(written, cancel)
        cancel.check()
        yield PreparedDisc(
            plan=plan,
            pcm=image,
            sha256=digest.hexdigest(),
            written_pcm=written,
            written_sha256=written_hash,
            write_offset=write_offset,
            dropped=dropped,
        )
    finally:
        try:
            shutil.rmtree(root)
        except OSError as error:
            warning(f"Temporary audio could not be removed from {root}: {error}")


def _copy(
    stream: BinaryIO, output: BinaryIO, count: int, cancel: CancellationToken
) -> None:
    while count:
        cancel.check()
        block = stream.read(min(count, BLOCK_BYTES))
        if not block:
            raise ValueError("Prepared audio changed during offset correction")
        output.write(block)
        count -= len(block)


def _dropped_is_silent(stream: BinaryIO, count: int, cancel: CancellationToken) -> bool:
    silent = True
    while count:
        cancel.check()
        block = stream.read(min(count, BLOCK_BYTES))
        if not block:
            raise ValueError("Prepared audio changed during offset correction")
        silent = silent and block.count(0) == len(block)
        count -= len(block)
    return silent


def _shift(
    source: Path,
    target: Path,
    offset: int,
    cancel: CancellationToken,
    *,
    silent_prefix: bool,
) -> DroppedEdgeFrames:
    """Move the audio by `offset` samples and drop what leaves the disc.

    A positive offset delays the audio, a negative one sends it earlier. The
    session's first two seconds are its first track's silent pregap, so they
    stay in place and audio moved earlier cannot enter them.
    """
    size = source.stat().st_size
    fixed = PREFIX_BYTES if silent_prefix else 0
    padding = min(abs(offset) * 4, size - fixed)

    with source.open("rb") as stream, target.open("xb") as output:
        _copy(stream, output, fixed, cancel)

        if offset > 0:
            output.write(bytes(padding))
            _copy(stream, output, size - fixed - padding, cancel)
            silent = _dropped_is_silent(stream, padding, cancel)
            return DroppedEdgeFrames(trailing=padding // 4, trailing_silent=silent)

        silent = _dropped_is_silent(stream, padding, cancel)
        _copy(stream, output, size - fixed - padding, cancel)
        output.write(bytes(padding))
        return DroppedEdgeFrames(leading=padding // 4, leading_silent=silent)
