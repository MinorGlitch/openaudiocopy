"""Original scalar silence meter for differential tests."""

import struct
from dataclasses import dataclass

from openaudiocopy.core.extraction.samples import PcmBlock
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange


@dataclass(frozen=True, slots=True)
class SilenceMeasurement:
    requested: SampleRange
    observed_frames: int
    silent_frames: int
    peak: int
    first_sound: SampleFramePosition | None
    last_sound: SampleFramePosition | None

    @property
    def complete(self) -> bool:
        return self.observed_frames == self.requested.frames

    @property
    def silence_percent(self) -> float | None:
        if not self.observed_frames:
            return None
        return 100 * self.silent_frames / self.observed_frames


class SilenceMeter:
    def __init__(self, requested: SampleRange) -> None:
        self.requested = requested
        self._next = requested.start
        self._observed = 0
        self._silent = 0
        self._peak = 0
        self._first: SampleFramePosition | None = None
        self._last: SampleFramePosition | None = None

    def update(self, block: PcmBlock) -> None:
        if (
            len(block.pcm) % 4
            or block.start != self._next
            or block.start + block.frames > self.requested.end
        ):
            raise ValueError("Silence analysis needs contiguous complete stereo frames")

        self._next = SampleFramePosition(block.start + block.frames)
        if not block.observed:
            return

        self._observed += block.frames
        if not any(block.pcm):
            self._silent += block.frames
            return

        for offset, (left, right) in enumerate(struct.iter_unpack("<hh", block.pcm)):
            peak = max(abs(left), abs(right))
            if peak == 0:
                self._silent += 1
                continue
            self._peak = max(self._peak, peak)
            position = SampleFramePosition(block.start + offset)
            if self._first is None:
                self._first = position
            self._last = position

    def measurement(self) -> SilenceMeasurement:
        return SilenceMeasurement(
            requested=self.requested,
            observed_frames=self._observed,
            silent_frames=self._silent,
            peak=self._peak,
            first_sound=self._first,
            last_sound=self._last,
        )
