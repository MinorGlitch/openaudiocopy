"""Coordinate file decoding and portable comparison without owning playback or UI."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from openaudiocopy.audiofiles.blocks import audio_blocks
from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.core.comparison.model import (
    CompareOptions,
    Difference,
    OffsetAnalysis,
    ScanResult,
    region,
)
from openaudiocopy.core.comparison.offsets import detect_offset
from openaudiocopy.core.comparison.scan import compare_pcm
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.units import SampleRange


@dataclass(frozen=True, slots=True)
class CompareProgress:
    stage: str
    done: int = 0
    total: int = 0


@dataclass(frozen=True, slots=True)
class FileComparison:
    first: FileSource
    second: FileSource
    exact: ScanResult
    offset: OffsetAnalysis
    aligned: ScanResult | None = None

    @property
    def displayed(self) -> ScanResult:
        return self.aligned if self.aligned is not None else self.exact


def _window(
    source: FileSource, start: int, frames: int, cancel: CancellationToken
) -> bytes:
    pieces = bytearray()

    def consume(block: bytes) -> None:
        if len(pieces) + len(block) > frames * 4:
            raise ValueError("Audio probe exceeded its requested length")
        pieces.extend(block)

    source.stream((region(start, start + frames),), cancel, consume)
    return bytes(pieces)


def compare_files(
    first: Path,
    second: Path,
    options: CompareOptions,
    cancel: CancellationToken,
    progress: Callable[[CompareProgress], None] = lambda _: None,
) -> FileComparison:
    cancel.check()
    progress(CompareProgress("Checking audio files"))
    a, b = FileSource.inspect(first, cancel), FileSource.inspect(second, cancel)
    cancel.check()

    progress(CompareProgress("Checking sample offset"))
    offset = detect_offset(
        a.frames,
        b.frames,
        lambda start, count: _window(a, start, count, cancel),
        lambda start, count: _window(b, start, count, cancel),
        options,
        cancel,
        lambda done, total: progress(
            CompareProgress("Checking sample offset", done, total)
        ),
    )

    def scan(shift: int, stage: str) -> ScanResult:
        progress(CompareProgress(stage, 0, a.frames + b.frames))
        with (
            audio_blocks(a, cancel) as first_blocks,
            audio_blocks(b, cancel) as second_blocks,
        ):
            return compare_pcm(
                first_blocks,
                second_blocks,
                a.frames,
                b.frames,
                options,
                cancel,
                offset=shift,
                progress=lambda done, total: progress(
                    CompareProgress(stage, done, total)
                ),
            )

    exact = scan(0, "Comparing complete audio")
    aligned = None
    if offset.frames is not None and offset.frames != 0 and not exact.identical:
        aligned = scan(offset.frames, "Comparing aligned audio")
    a.check_identity()
    b.check_identity()
    cancel.check()
    return FileComparison(a, b, exact, offset, aligned)


def audition_region(
    result: FileComparison,
    difference: Difference,
    *,
    second: bool,
    context: int = 88200,
    limit: int = 441000,
) -> SampleRange | None:
    """Bound an audition around the same comparison position in either file."""
    if context < 0 or limit <= context:
        raise ValueError("Audition length must exceed its nonnegative context")
    selected = difference.second if second else difference.first
    if selected is None:
        return None
    frames = result.second.frames if second else result.first.frames
    before = min(context, selected.start)
    after = min(context, frames - selected.end)
    if difference.first is not None and difference.second is not None:
        # Both auditions must begin at corresponding audio, even at file edges.
        before = min(before, difference.first.start, difference.second.start)
        after = min(
            after,
            result.first.frames - difference.first.end,
            result.second.frames - difference.second.end,
        )
    start = selected.start - before
    end = min(selected.end + after, start + limit)
    return region(start, end)
