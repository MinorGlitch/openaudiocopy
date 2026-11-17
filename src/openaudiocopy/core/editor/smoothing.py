"""Five-point smoothing with unchanged neighbors and stable edge handling."""

from collections.abc import Iterator
from dataclasses import dataclass

import numpy as np

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.units import SampleRange
from openaudiocopy.core.spectral.model import AudioSamples

from .effect_samples import (
    blocks,
    channels_valid,
    read,
    validate_chunk,
    validate_region,
)


@dataclass(frozen=True, slots=True)
class Smooth:
    channels: int = 3

    def __post_init__(self) -> None:
        channels_valid(self.channels)


def render_smoothing(
    source: AudioSamples,
    region: SampleRange,
    effect: Smooth,
    cancel: CancellationToken,
    chunk_frames: int,
) -> Iterator[bytes]:
    validate_region(source, region)
    validate_chunk(chunk_frames)
    cancel.check()

    for first, count in blocks(region, 16_384):
        begin = max(0, first - 2)
        end = min(source.frames, first + count + 2)
        samples = np.asarray(read(source, begin, end - begin, cancel), dtype=np.int64)
        samples = samples.reshape(end - begin, 2)
        # Repeat the closest document sample at an edge. A constant signal stays
        # constant, and no fabricated short-read bytes enter the calculation.
        before = max(0, 2 - first)
        after = max(0, first + count + 2 - source.frames)
        samples = np.pad(samples, ((before, after), (0, 0)), mode="edge")
        numerator = (
            samples[:count]
            + 2 * samples[1 : count + 1]
            + 4 * samples[2 : count + 2]
            + 2 * samples[3 : count + 3]
            + samples[4 : count + 4]
        )
        values = np.where(numerator < 0, -((-numerator) // 10), numerator // 10)
        output = samples[2 : count + 2].copy()
        for channel in (0, 1):
            if effect.channels & (1 << channel):
                output[:, channel] = values[:, channel]

        pcm = output.astype("<i2").tobytes()
        for offset in range(0, len(pcm), chunk_frames * 4):
            cancel.check()
            yield pcm[offset : offset + chunk_frames * 4]
