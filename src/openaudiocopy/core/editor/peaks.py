"""Maximum sample-peak location and EAC's separate edit/listen intervals."""

from dataclasses import dataclass

import numpy as np

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.spectral.model import SAMPLE_RATE, AudioSamples, Progress

from .effect_samples import (
    blocks,
    channels_valid,
    read,
    validate_chunk,
    validate_region,
)


@dataclass(frozen=True, slots=True)
class PeakResult:
    frame: int
    sample: int
    channel: int
    selection_range: SampleRange
    audition_range: SampleRange

    @property
    def magnitude(self) -> int:
        return abs(self.sample)


def _range(first: int, end: int) -> SampleRange:
    return SampleRange(SampleFramePosition(first), SampleFramePosition(end))


def scan_peak(
    source: AudioSamples,
    cancel: CancellationToken,
    *,
    region: SampleRange | None = None,
    channels: int = 3,
    chunk_frames: int = 16_384,
    progress: Progress | None = None,
) -> PeakResult | None:
    """Find the first largest absolute sample, considering left before right.

    Silence has no peak to select or audition. Range selection is eight frames
    around the maximum (three before, five from it); audition is one second on
    either side. Both intervals include the final frame when clipped at EOF.
    """
    channels_valid(channels)
    validate_chunk(chunk_frames)
    cancel.check()
    if region is None:
        if not source.frames:
            return None
        region = _range(0, source.frames)
    validate_region(source, region)

    magnitude = 0
    frame = 0
    sample = 0
    channel = 0
    for first, count in blocks(region, chunk_frames):
        samples = np.asarray(read(source, first, count, cancel), dtype=np.int64)
        absolute = np.abs(samples)
        if channels != 3:
            excluded = 1 if channels == 1 else 0
            absolute[excluded::2] = 0
        index = int(absolute.argmax())
        largest = int(absolute[index])
        if largest > magnitude:
            magnitude = largest
            frame = first + index // 2
            sample = int(samples[index])
            channel = index % 2
        if progress is not None:
            progress(first + count - region.start, region.frames)
        cancel.check()

    if not magnitude:
        return None
    return PeakResult(
        frame=frame,
        sample=sample,
        channel=channel,
        selection_range=_range(max(0, frame - 3), min(source.frames, frame + 5)),
        audition_range=_range(
            max(0, frame - SAMPLE_RATE), min(source.frames, frame + SAMPLE_RATE)
        ),
    )
