"""Removed noise is the difference from the already rendered, rounded PCM."""

from array import array
from collections.abc import Iterator

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.units import SampleRange
from openaudiocopy.core.spectral.model import AudioSamples

from .effect_samples import (
    blocks,
    channels_valid,
    encode,
    read,
    validate_chunk,
    validate_region,
)


def removed_noise(
    original: AudioSamples,
    processed: AudioSamples,
    region: SampleRange,
    cancel: CancellationToken,
    *,
    channels: int = 3,
    chunk_frames: int = 16_384,
) -> Iterator[bytes]:
    """Yield selection-length stereo PCM; unselected channels contain zero.

    Both sources use the original document coordinates. Subtraction happens
    after the normal filter's rounding and clipping, with no second filtering
    pass. The integer difference is exact until saturation to signed 16-bit.
    """
    validate_region(original, region)
    validate_region(processed, region)
    validate_chunk(chunk_frames)
    channels_valid(channels)
    if original.frames != processed.frames:
        raise ValueError("Processed audio length differs from the original")

    for first, count in blocks(region, chunk_frames):
        before = read(original, first, count, cancel)
        after = read(processed, first, count, cancel)
        difference = array("h", [0]) * (count * 2)
        for channel in (0, 1):
            if channels & (1 << channel):
                for index in range(channel, count * 2, 2):
                    value = before[index] - after[index]
                    difference[index] = max(-32768, min(32767, value))
        cancel.check()
        yield encode(difference)
