"""EAC-style delay equations over unchanged, bounded stereo PCM windows."""

from collections.abc import Iterator
from dataclasses import dataclass

import numpy as np
import numpy.typing as npt

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.units import SampleRange
from openaudiocopy.core.spectral.model import AudioSamples

from .effect_samples import (
    MAX_CHUNK_FRAMES,
    blocks,
    channels_valid,
    read,
    validate_chunk,
    validate_region,
)

type Samples = npt.NDArray[np.int64]
PROCESS_FRAMES = 16_384


def _integer(value: int, minimum: int, maximum: int, name: str) -> None:
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{name} must be an integer between {minimum} and {maximum}")


@dataclass(frozen=True, slots=True)
class Echo:
    delay_frames: int = 8820
    gain_percent: int = 70
    channels: int = 3

    def __post_init__(self) -> None:
        channels_valid(self.channels)
        _integer(self.delay_frames, 0, 88_200, "Echo delay")
        _integer(self.gain_percent, 0, 100, "Echo volume")


@dataclass(frozen=True, slots=True)
class Phaser:
    delay_frames: int = 441
    gain_percent: int = 70
    channels: int = 3

    def __post_init__(self) -> None:
        channels_valid(self.channels)
        _integer(self.delay_frames, 0, 2205, "Phaser delay")
        _integer(self.gain_percent, 0, 100, "Phaser volume")


@dataclass(frozen=True, slots=True)
class Flanger:
    delay_frames: int = 4410
    period_frames: int = 441
    gain_percent: int = 70
    channels: int = 3

    def __post_init__(self) -> None:
        channels_valid(self.channels)
        _integer(self.delay_frames, 0, 88_200, "Flanger delay")
        _integer(self.period_frames, 1, 88_200, "Flanger period")
        _integer(self.gain_percent, 0, 100, "Flanger volume")


@dataclass(frozen=True, slots=True)
class Reverb:
    delays_frames: tuple[int, ...] = (10, 124, 203, 391, 605, 952)
    gains_percent: tuple[int, ...] = (60, 70, 78, 65, 43, 27)
    channels: int = 3

    def __post_init__(self) -> None:
        channels_valid(self.channels)
        if type(self.delays_frames) is not tuple or len(self.delays_frames) != 6:
            raise ValueError("Reverb needs six delays")
        if type(self.gains_percent) is not tuple or len(self.gains_percent) != 6:
            raise ValueError("Reverb needs six volumes")
        for delay in self.delays_frames:
            _integer(delay, 0, 8820, "Reverb delay")
        for gain in self.gains_percent:
            _integer(gain, 0, 100, "Reverb volume")


type Delay = Echo | Phaser | Flanger | Reverb


def _context(
    source: AudioSamples, first: int, count: int, cancel: CancellationToken
) -> Samples:
    """Read original history, extending only the document's edges with zero."""
    result = np.zeros((count, 2), dtype=np.int64)
    begin = max(0, first)
    end = min(source.frames, first + count)
    for start in range(begin, end, MAX_CHUNK_FRAMES):
        size = min(MAX_CHUNK_FRAMES, end - start)
        pcm = read(source, start, size, cancel)
        result[start - first : start - first + size] = np.asarray(
            pcm, dtype=np.int64
        ).reshape(size, 2)
    return result


def _divide(values: Samples, denominator: int) -> Samples:
    return np.where(values < 0, -((-values) // denominator), values // denominator)


def _delayed(
    source: AudioSamples,
    first: int,
    count: int,
    start: int,
    effect: Echo | Phaser | Flanger,
    cancel: CancellationToken,
) -> Samples:
    delay = effect.delay_frames
    if not isinstance(effect, Flanger):
        return _context(source, first - delay, count, cancel)

    # One phase per stereo frame. Periodic integer reduction prevents precision
    # loss on long documents and keeps phase independent of output chunk size.
    displacement = flanger_displacement(first, count, start, effect)
    history = _context(source, first - delay, count + delay, cancel)
    return history[np.arange(count) + displacement]


def flanger_displacement(
    first: int, count: int, start: int, effect: Flanger
) -> Samples:
    positions = np.arange(first - start, first - start + count, dtype=np.int64)
    phase = (positions % effect.period_frames) * (2 * np.pi / effect.period_frames)
    displacement = np.trunc((np.sin(phase) + 1) * 0.5 * effect.delay_frames).astype(
        np.int64
    )
    np.clip(displacement, 0, effect.delay_frames, out=displacement)
    return displacement


def render_delay(
    source: AudioSamples,
    region: SampleRange,
    effect: Delay,
    cancel: CancellationToken,
    chunk_frames: int,
) -> Iterator[bytes]:
    validate_region(source, region)
    validate_chunk(chunk_frames)
    cancel.check()

    for first, count in blocks(region, PROCESS_FRAMES):
        original = np.asarray(read(source, first, count, cancel), dtype=np.int64)
        original = original.reshape(count, 2)
        numerator = original * 100
        if isinstance(effect, Reverb):
            for delay, gain in zip(
                effect.delays_frames, effect.gains_percent, strict=True
            ):
                if gain:
                    numerator += gain * _context(source, first - delay, count, cancel)
            denominator = 100 + 4 * sum(effect.gains_percent) // 10
        else:
            gain = effect.gain_percent
            if gain:
                history = _delayed(source, first, count, region.start, effect, cancel)
                if isinstance(effect, Echo):
                    numerator += gain * history
                elif isinstance(effect, Phaser):
                    numerator -= gain * history
                else:
                    # This extra integer division is present in EAC's flanger
                    # equation; its depth is not the same as the phaser's.
                    numerator -= _divide(gain * history, 100)
            denominator = 100 + 5 * gain // 10

        processed = np.clip(_divide(numerator, denominator), -32768, 32767)
        for channel in (0, 1):
            if effect.channels & (1 << channel):
                original[:, channel] = processed[:, channel]
        pcm = original.astype("<i2").tobytes()
        for offset in range(0, len(pcm), chunk_frames * 4):
            cancel.check()
            yield pcm[offset : offset + chunk_frames * 4]
