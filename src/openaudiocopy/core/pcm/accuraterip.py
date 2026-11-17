"""Streaming AccurateRip v1/v2 over offset-corrected track PCM."""

from dataclasses import dataclass

from openaudiocopy_kernels import accuraterip

from openaudiocopy.core.models.units import (
    FRAME_BYTES,
    SampleFrameCount,
    SampleFramePosition,
    SampleRange,
)

MASK32 = 0xFFFFFFFF
EDGE_FRAMES = 2940


def checksum_window(
    frames: SampleFrameCount, *, first: bool, last: bool
) -> SampleRange:
    if type(frames) is not int or not 0 < frames < 2**31:
        raise ValueError("AccurateRip requires a positive signed-32-bit track length")
    start = min(EDGE_FRAMES - 1 if first else 0, frames)
    end = max(start, frames - EDGE_FRAMES if last else frames)
    return SampleRange(SampleFramePosition(start), SampleFramePosition(end))


@dataclass(frozen=True, slots=True)
class AccurateRipDigest:
    v1: int
    v2: int
    frames: SampleFrameCount
    window: SampleRange
    missing_frames: SampleFrameCount

    @property
    def complete(self) -> bool:
        return self.window.frames > 0 and self.missing_frames == 0


class AccurateRipChecksums:
    """Weights start at one and are never reset at buffer boundaries.

    The first audio track includes weight 2940, skipping 2939 stereo frames.
    The last audio track excludes its final 2940 frames. Both rules apply to
    a single-track disc. Missing audio outside that window does not affect AR,
    but callers must still report it as incomplete source/output coverage.
    """

    def __init__(self, frames: SampleFrameCount, *, first: bool, last: bool) -> None:
        self.window = checksum_window(frames, first=first, last=last)

        self._frames = frames
        self._position = 0
        self._v1 = 0
        self._v2 = 0
        self._missing = 0

    def update(self, pcm: bytes, *, observed: bool = True) -> None:
        if len(pcm) % FRAME_BYTES:
            raise ValueError("AccurateRip needs whole stereo sample frames")

        frames = len(pcm) // FRAME_BYTES
        if self._position + frames > self._frames:
            raise ValueError("PCM extends beyond the track checksum range")

        start = max(self._position, self.window.start)
        end = min(self._position + frames, self.window.end)

        if start < end:
            low, folded = accuraterip(
                pcm,
                first=start - self._position,
                count=end - start,
                weight=start + 1,
            )
            self._v1 = (self._v1 + low) & MASK32
            self._v2 = (self._v2 + folded) & MASK32

            if not observed:
                self._missing += end - start

        self._position += frames

    def digest(self) -> AccurateRipDigest:
        if self._position != self._frames:
            raise ValueError("Track checksum range is incomplete")

        return AccurateRipDigest(
            self._v1,
            self._v2,
            self._frames,
            self.window,
            SampleFrameCount(self._missing),
        )
