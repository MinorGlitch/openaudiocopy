"""Small shared PCM operations for editor effects."""

import math
import sys
from array import array
from collections.abc import Iterator

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.units import SampleRange
from openaudiocopy.core.spectral.model import AudioSamples

MAX_CHUNK_FRAMES = 65_536


def channels_valid(channels: int) -> None:
    if type(channels) is not int or channels not in (1, 2, 3):
        raise ValueError("Choose the left channel, right channel, or both")


def finite_range(value: float, lower: float, upper: float, name: str) -> None:
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    if not lower <= value <= upper:
        raise ValueError(f"{name} must be between {lower:g} and {upper:g}")


def validate_region(source: AudioSamples, region: SampleRange) -> None:
    if not 0 <= region.start < region.end <= source.frames:
        raise ValueError("Choose a nonempty selection inside the audio")


def validate_chunk(chunk_frames: int) -> None:
    if type(chunk_frames) is not int or not 1 <= chunk_frames <= MAX_CHUNK_FRAMES:
        raise ValueError("Audio chunks must contain 1 to 65536 frames")


def decode(pcm: bytes) -> array[int]:
    if len(pcm) % 4:
        raise ValueError("Audio contains an incomplete stereo frame")
    samples = array("h")
    samples.frombytes(pcm)
    if sys.byteorder != "little":
        samples.byteswap()
    return samples


def encode(samples: array[int]) -> bytes:
    if sys.byteorder == "little":
        return samples.tobytes()
    result = array("h", samples)
    result.byteswap()
    return result.tobytes()


def read(
    source: AudioSamples, start: int, count: int, cancel: CancellationToken
) -> array[int]:
    cancel.check()
    if not 0 <= start <= start + count <= source.frames:
        raise ValueError("Audio read is outside the document")
    pcm = source.read(start, count, cancel)
    if len(pcm) != count * 4:
        raise ValueError("Audio source returned an incomplete stereo PCM block")
    cancel.check()
    return decode(pcm)


def context(
    source: AudioSamples, start: int, count: int, cancel: CancellationToken
) -> array[int]:
    """Zero extension applies only outside the file, never to a short read."""
    first = max(0, start)
    end = min(source.frames, start + count)
    result = array("h", [0]) * (count * 2)
    if first < end:
        offset = (first - start) * 2
        result[offset : offset + (end - first) * 2] = read(
            source, first, end - first, cancel
        )
    return result


def blocks(region: SampleRange, chunk_frames: int) -> Iterator[tuple[int, int]]:
    for first in range(region.start, region.end, chunk_frames):
        yield first, min(chunk_frames, region.end - first)


def rounded_sample(value: float) -> int:
    """Symmetric nearest-integer rounding, with half samples away from zero."""
    if value >= 32767:
        return 32767
    if value <= -32768:
        return -32768
    if value >= 0:
        return math.floor(value + 0.5)
    return math.ceil(value - 0.5)


def trunc_div(numerator: int, denominator: int) -> int:
    quotient = abs(numerator) // denominator
    return -quotient if numerator < 0 else quotient


class SampleCache:
    """A single read window for nearby restoration probes."""

    def __init__(self, source: AudioSamples, cancel: CancellationToken) -> None:
        self.source = source
        self.cancel = cancel
        self.first = 0
        self.samples = array("h")

    def sample(self, frame: int, channel: int) -> int:
        if not 0 <= frame < self.source.frames:
            raise ValueError("Restoration requires surrounding audio samples")
        if not self.first <= frame < self.first + len(self.samples) // 2:
            self.first = max(0, frame - 256)
            count = min(16_384, self.source.frames - self.first)
            self.samples = read(self.source, self.first, count, self.cancel)
        return self.samples[(frame - self.first) * 2 + channel]
