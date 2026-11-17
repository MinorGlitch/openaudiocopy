"""Reviewed removal of sector-aligned digital silence from an audio image."""

from dataclasses import dataclass

import numpy as np

from openaudiocopy.core.models.units import (
    FRAMES_PER_SECTOR,
    SampleFramePosition,
    SampleRange,
)

from .model import CueDocument
from .parser import cue_tokens, parse_cue


def interval(start: int, end: int) -> SampleRange:
    return SampleRange(SampleFramePosition(start), SampleFramePosition(end))


@dataclass(frozen=True, slots=True)
class GapCandidate:
    track: int
    boundary: int
    window: SampleRange
    silence: SampleRange | None
    removal: SampleRange | None
    reason: str = ""


class SilenceScan:
    """Find the first longest exact-zero stereo run, including block boundaries."""

    def __init__(self, window: SampleRange) -> None:
        self.window = window
        self.best: SampleRange | None = None
        self._run: int | None = None
        self._end = int(window.start)

    def feed(self, start: int, pcm: bytes) -> None:
        left = max(start, self.window.start)
        right = min(start + len(pcm) // 4, self.window.end)
        if left >= right:
            return
        if left != self._end:
            raise ValueError("Silence scan needs consecutive audio")

        words = np.frombuffer(pcm, dtype="<u4")
        zero = words[left - start : right - start] == 0
        edges = np.flatnonzero(np.diff(zero.astype(np.int8))) + 1
        boundaries = [0, *edges.tolist(), len(zero)]
        for a, b in zip(boundaries, boundaries[1:], strict=False):
            if zero[a]:
                if self._run is None:
                    self._run = left + a
                end = left + b
                if self.best is None or end - self._run > self.best.frames:
                    self.best = interval(self._run, end)
            else:
                self._run = None
        self._end = right


def search_windows(
    document: CueDocument, frames: int
) -> tuple[tuple[int, int, SampleRange], ...]:
    if len(document.files) != 1:
        raise ValueError("Choose a CUE sheet for one WAV image")
    if frames <= 0 or frames % FRAMES_PER_SECTOR:
        raise ValueError("The image must contain complete CD sectors")
    if any(i.frame >= frames for t in document.tracks for i in t.indices):
        raise ValueError("A CUE index extends beyond the image")

    windows = []
    previous_end = 0
    for track in document.tracks[1:]:
        boundary = next(int(i.frame) for i in track.indices if i.number == 1)
        start = max(previous_end, boundary - 750 * FRAMES_PER_SECTOR)
        end = min(frames, boundary + 300 * FRAMES_PER_SECTOR)
        # Closely spaced tracks can have overlapping search windows. Each
        # sample is inspected for one candidate, matching EAC's forward scan.
        start = min(start, end)
        windows.append((track.number, boundary, interval(start, end)))
        previous_end = end
    return tuple(windows)


def candidate(
    document: CueDocument,
    track: int,
    boundary: int,
    scanner: SilenceScan,
) -> GapCandidate:
    silence = scanner.best
    removal = None
    reason = "No digital silence"
    if silence is not None:
        start = (
            (silence.start + FRAMES_PER_SECTOR - 1) // FRAMES_PER_SECTOR
        ) * FRAMES_PER_SECTOR
        end = (silence.end // FRAMES_PER_SECTOR) * FRAMES_PER_SECTOR
        reason = "Less than one complete silent sector"
        if start < end:
            removal = interval(start, end)
            reason = ""
            for other in document.tracks:
                for index in other.indices:
                    if start < index.frame < end and (other.number, index.number) != (
                        track,
                        1,
                    ):
                        reason = (
                            f"Contains track {other.number:02d} "
                            f"INDEX {index.number:02d}"
                        )
                        removal = None
    return GapCandidate(track, boundary, scanner.window, silence, removal, reason)


def moved_position(position: int, removals: tuple[SampleRange, ...]) -> int:
    return position - sum(max(0, min(position, r.end) - r.start) for r in removals)


def retained_ranges(
    frames: int, removals: tuple[SampleRange, ...]
) -> tuple[SampleRange, ...]:
    previous = 0
    ranges = []
    for removal in removals:
        if removal.start < previous or removal.end > frames or not removal.frames:
            raise ValueError("Selected gaps overlap or exceed the image")
        if removal.start % FRAMES_PER_SECTOR or removal.end % FRAMES_PER_SECTOR:
            raise ValueError("Remove complete CD sectors only")
        if previous < removal.start:
            ranges.append(interval(previous, removal.start))
        previous = int(removal.end)
    if previous < frames:
        ranges.append(interval(previous, frames))
    return tuple(ranges)


def validate_removals(
    document: CueDocument, frames: int, removals: tuple[SampleRange, ...]
) -> None:
    retained_ranges(frames, removals)
    starts = tuple(
        moved_position(int(index.frame), removals)
        for track in document.tracks
        for index in track.indices
        if index.number == 1
    )
    final = frames - sum(r.frames for r in removals)
    if (
        not starts
        or final <= starts[-1]
        or any(a >= b for a, b in zip(starts, starts[1:], strict=False))
    ):
        raise ValueError("Removing these gaps would leave an empty track")


def rewrite_cue(
    text: str,
    filename: str,
    removals: tuple[SampleRange, ...],
    *,
    cdtext_filename: str | None = None,
) -> bytes:
    """Keep every metadata declaration; rewrite only FILE and INDEX addresses."""
    if any(c in filename + (cdtext_filename or "") for c in '\r\n"'):
        raise ValueError("Output filename cannot be represented in CUE")
    lines = []
    for line in text.splitlines(keepends=True):
        parts = cue_tokens(line)
        command = parts[0].upper() if parts else ""
        indentation = line[: len(line) - len(line.lstrip())]
        ending = line[len(line.rstrip("\r\n")) :]
        if command == "FILE":
            line = f'{indentation}FILE "{filename}" WAVE{ending}'
        elif command == "INDEX":
            minutes, seconds, sectors = map(int, parts[2].split(":"))
            frame = ((minutes * 60 + seconds) * 75 + sectors) * FRAMES_PER_SECTOR
            shifted = moved_position(frame, removals) // FRAMES_PER_SECTOR
            minutes, rest = divmod(shifted, 75 * 60)
            seconds, sectors = divmod(rest, 75)
            stamp = f"{minutes:02d}:{seconds:02d}:{sectors:02d}"
            line = f"{indentation}INDEX {int(parts[1]):02d} {stamp}{ending}"
        elif command == "CDTEXTFILE":
            if cdtext_filename is None:
                raise ValueError("The CUE needs its CD-Text file")
            line = f'{indentation}CDTEXTFILE "{cdtext_filename}"{ending}'
        lines.append(line)
    data = "".join(lines).encode("utf-8-sig")
    parse_cue(data)
    return data
