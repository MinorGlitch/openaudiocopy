"""Streaming CD 50/15 microsecond de-emphasis, after source verification."""

from openaudiocopy_kernels import pcm_deemphasis

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.emphasis import (
    Emphasis,
    EmphasisRegion,
    validate_regions,
)

# The slower filter pole is below 0.645. This lead-in reduces any bounded
# previous 16-bit history below 1e-40 sample units, without decoding whole tracks.
PREROLL_FRAMES = 256


class DeemphasisFilter:
    def __init__(self) -> None:
        self.state: tuple[float, ...] = (0.0,) * 8

    def process(self, pcm: bytes) -> bytes:
        output, self.state = pcm_deemphasis(pcm, self.state)
        return output


class EmphasisProcessor:
    def __init__(
        self,
        regions: tuple[EmphasisRegion, ...],
        frames: int,
        cancel: CancellationToken,
    ) -> None:
        validate_regions(regions, frames)
        # Only PRESENT intervals are filtered. Callers choosing a corrected
        # export must resolve unknown indications before reaching this DSP stage;
        # audible analysis leaves them unchanged, like playback.
        self.regions = regions
        self.frames = frames
        self.cancel = cancel
        self.position = 0
        self.index = 0
        self.filter = DeemphasisFilter()
        self.previous = Emphasis.ABSENT

    def process(self, pcm: bytes) -> bytes:
        self.cancel.check()
        count, partial = divmod(len(pcm), 4)
        if partial or self.position + count > self.frames:
            raise ValueError("De-emphasis block exceeds the audio extent")
        if not self.regions:
            self.position += count
            return pcm

        parts = []
        offset = 0
        while offset < count:
            self.cancel.check()
            region = self.regions[self.index]
            size = min(count - offset, region.end - self.position, 16384)
            block = pcm[offset * 4 : (offset + size) * 4]
            if region.status == Emphasis.PRESENT:
                if self.previous != Emphasis.PRESENT:
                    self.filter = DeemphasisFilter()
                block = self.filter.process(block)
            self.previous = region.status
            parts.append(block)
            offset += size
            self.position += size
            if self.position == region.end:
                self.index += 1
        return b"".join(parts)

    def finish(self) -> None:
        self.cancel.check()
        if self.position != self.frames:
            raise ValueError("De-emphasis ended before the audio was complete")
