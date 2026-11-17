"""Typed audio edits rendered as bounded stereo PCM chunks."""

import math
from array import array
from collections.abc import Iterator
from dataclasses import dataclass
from enum import StrEnum

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.units import SampleRange
from openaudiocopy.core.spectral.model import AudioSamples

from .delays import Echo, Flanger, Phaser, Reverb, render_delay
from .effect_samples import (
    blocks,
    channels_valid,
    encode,
    finite_range,
    read,
    rounded_sample,
    trunc_div,
    validate_chunk,
    validate_region,
)
from .filters import Equalizer, NoiseReduction, render_filter
from .filters import NoiseProfile as NoiseProfile
from .filters import profile_noise as profile_noise
from .restoration import (
    GlitchRepair,
    Interpolate,
    render_glitch_repair,
    render_interpolation,
)
from .restoration import Pop as Pop
from .restoration import find_pops as find_pops
from .smoothing import Smooth, render_smoothing
from .waveform_replacement import ReplaceFrequencies
from .waveform_replacement import render_replacement as render_waveform_replacement


@dataclass(frozen=True, slots=True)
class Gain:
    db: float = 0.0
    channels: int = 3

    def __post_init__(self) -> None:
        channels_valid(self.channels)
        finite_range(self.db, -120, 48, "Gain")


@dataclass(frozen=True, slots=True)
class Fade:
    start_gain: float = 0.0
    end_gain: float = 1.0
    logarithmic: bool = False
    channels: int = 3

    def __post_init__(self) -> None:
        channels_valid(self.channels)
        finite_range(self.start_gain, 0, 16, "Starting gain")
        finite_range(self.end_gain, 0, 16, "Ending gain")
        if type(self.logarithmic) is not bool:
            raise ValueError("Choose a linear or logarithmic fade")


@dataclass(frozen=True, slots=True)
class Normalize:
    target_dbfs: float = 0.0
    channels: int = 3

    def __post_init__(self) -> None:
        channels_valid(self.channels)
        finite_range(self.target_dbfs, -120, 0, "Normalization peak")


@dataclass(frozen=True, slots=True)
class DC:
    """Add sample-unit corrections; None estimates the selected channel's mean."""

    left: int | None = None
    right: int | None = None
    channels: int = 3

    def __post_init__(self) -> None:
        channels_valid(self.channels)
        for offset in (self.left, self.right):
            if offset is not None and (
                type(offset) is not int or not -65_535 <= offset <= 65_535
            ):
                raise ValueError("DC correction must be an integer sample offset")


@dataclass(frozen=True, slots=True)
class Reverse:
    channels: int = 3

    def __post_init__(self) -> None:
        channels_valid(self.channels)


class ChannelMode(StrEnum):
    SWAP = "swap"
    MONO = "mono"
    LEFT_TO_RIGHT = "left-to-right"
    RIGHT_TO_LEFT = "right-to-left"
    INVERT = "invert"


@dataclass(frozen=True, slots=True)
class Channels:
    mode: ChannelMode = ChannelMode.SWAP
    channels: int = 3

    def __post_init__(self) -> None:
        channels_valid(self.channels)
        if not isinstance(self.mode, ChannelMode):
            raise ValueError("Choose a supported channel operation")


type Effect = (
    Gain
    | Fade
    | Normalize
    | DC
    | Reverse
    | Channels
    | Equalizer
    | NoiseReduction
    | Interpolate
    | GlitchRepair
    | Smooth
    | Echo
    | Phaser
    | Flanger
    | Reverb
    | ReplaceFrequencies
)


def _peak(
    source: AudioSamples,
    region: SampleRange,
    channels: int,
    cancel: CancellationToken,
    chunk_frames: int,
) -> int:
    peak = 0
    for first, count in blocks(region, chunk_frames):
        samples = read(source, first, count, cancel)
        for channel in (0, 1):
            if channels & (1 << channel):
                peak = max(peak, max(abs(sample) for sample in samples[channel::2]))
    return peak


def _dc_offsets(
    source: AudioSamples,
    region: SampleRange,
    effect: DC,
    cancel: CancellationToken,
    chunk_frames: int,
) -> tuple[float, float]:
    offsets = [effect.left, effect.right]
    automatic = [
        channel
        for channel in (0, 1)
        if offsets[channel] is None and effect.channels & (1 << channel)
    ]
    sums = [0, 0]
    if automatic:
        for first, count in blocks(region, chunk_frames):
            samples = read(source, first, count, cancel)
            for channel in automatic:
                sums[channel] += sum(samples[channel::2])

    result = [0.0, 0.0]
    for channel, offset in enumerate(offsets):
        if offset is not None:
            result[channel] = float(offset)
        elif channel in automatic:
            result[channel] = -sums[channel] / region.frames
    return result[0], result[1]


def _fade_gain(effect: Fade, position: int, frames: int) -> float:
    # Both endpoints belong to the selected audio. A one-frame fade uses its start.
    if position == 0:
        return effect.start_gain
    if position == frames - 1:
        return effect.end_gain
    fraction = position / (frames - 1)
    if not effect.logarithmic:
        return effect.start_gain * (1 - fraction) + effect.end_gain * fraction
    if effect.start_gain == effect.end_gain == 0:
        return 0.0

    # A finite -96 dB floor defines the interior near a silent endpoint; the actual
    # endpoint remains exactly silent. This avoids EAC's hidden -48 dB replacement.
    first = max(effect.start_gain, 10 ** (-96 / 20))
    end = max(effect.end_gain, 10 ** (-96 / 20))
    return math.exp(math.log(first) * (1 - fraction) + math.log(end) * fraction)


def _channel_samples(left: int, right: int, mode: ChannelMode) -> tuple[int, int]:
    match mode:
        case ChannelMode.SWAP:
            return right, left
        case ChannelMode.MONO:
            mean = trunc_div(left + right, 2)
            return mean, mean
        case ChannelMode.LEFT_TO_RIGHT:
            return left, left
        case ChannelMode.RIGHT_TO_LEFT:
            return right, right
        case ChannelMode.INVERT:
            return min(32767, -left), min(32767, -right)


def _render_simple(
    source: AudioSamples,
    region: SampleRange,
    effect: Gain | Fade | Normalize | DC | Channels,
    cancel: CancellationToken,
    chunk_frames: int,
) -> Iterator[bytes]:
    factor = 1.0
    offsets = (0.0, 0.0)
    if isinstance(effect, Gain):
        factor = 10 ** (effect.db / 20)
    elif isinstance(effect, Normalize):
        peak = _peak(source, region, effect.channels, cancel, chunk_frames)
        if peak:
            factor = 32767 * 10 ** (effect.target_dbfs / 20) / peak
    elif isinstance(effect, DC):
        offsets = _dc_offsets(source, region, effect, cancel, chunk_frames)

    for first, count in blocks(region, chunk_frames):
        samples = read(source, first, count, cancel)
        for index in range(count):
            if index % 2048 == 0:
                cancel.check()
            if isinstance(effect, Fade):
                factor = _fade_gain(effect, first - region.start + index, region.frames)
            if isinstance(effect, Channels):
                converted = _channel_samples(
                    samples[index * 2], samples[index * 2 + 1], effect.mode
                )
                for channel in (0, 1):
                    if effect.channels & (1 << channel):
                        samples[index * 2 + channel] = converted[channel]
                continue

            for channel in (0, 1):
                if effect.channels & (1 << channel):
                    address = index * 2 + channel
                    samples[address] = rounded_sample(
                        samples[address] * factor + offsets[channel]
                    )
        cancel.check()
        yield encode(samples)


def _render_reverse(
    source: AudioSamples,
    region: SampleRange,
    effect: Reverse,
    cancel: CancellationToken,
    chunk_frames: int,
) -> Iterator[bytes]:
    for first, count in blocks(region, chunk_frames):
        backwards = read(
            source, region.end - (first - region.start) - count, count, cancel
        )
        output = (
            read(source, first, count, cancel)
            if effect.channels != 3
            else array("h", backwards)
        )
        for index in range(count):
            for channel in (0, 1):
                if effect.channels & (1 << channel):
                    output[index * 2 + channel] = backwards[
                        (count - 1 - index) * 2 + channel
                    ]
        cancel.check()
        yield encode(output)


def render_effect(
    source: AudioSamples,
    region: SampleRange,
    effect: Effect,
    cancel: CancellationToken,
    *,
    chunk_frames: int = 16_384,
) -> Iterator[bytes]:
    """Yield only replacement PCM for the selection; source contents stay unchanged."""
    validate_region(source, region)
    validate_chunk(chunk_frames)
    cancel.check()
    if isinstance(effect, (Equalizer, NoiseReduction)):
        yield from render_filter(source, region, effect, cancel, chunk_frames)
    elif isinstance(effect, Reverse):
        yield from _render_reverse(source, region, effect, cancel, chunk_frames)
    elif isinstance(effect, Interpolate):
        yield from render_interpolation(source, region, effect, cancel, chunk_frames)
    elif isinstance(effect, GlitchRepair):
        yield from render_glitch_repair(source, region, effect, cancel, chunk_frames)
    elif isinstance(effect, Smooth):
        yield from render_smoothing(source, region, effect, cancel, chunk_frames)
    elif isinstance(effect, (Echo, Phaser, Flanger, Reverb)):
        yield from render_delay(source, region, effect, cancel, chunk_frames)
    elif isinstance(effect, ReplaceFrequencies):
        yield from render_waveform_replacement(
            source, region, effect, cancel, chunk_frames
        )
    elif isinstance(effect, (Gain, Fade, Normalize, DC, Channels)):
        yield from _render_simple(source, region, effect, cancel, chunk_frames)
    else:
        raise ValueError("Unsupported audio effect")
