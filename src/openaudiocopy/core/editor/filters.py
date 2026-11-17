"""Streaming equalization and noise reduction using the shared native FFT."""

import math
from array import array
from collections.abc import Iterator
from dataclasses import dataclass

from openaudiocopy_kernels import RealFFT

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.units import SampleRange
from openaudiocopy.core.spectral.model import AudioSamples

from .effect_samples import (
    channels_valid,
    context,
    encode,
    finite_range,
    read,
    rounded_sample,
    validate_chunk,
    validate_region,
)

WINDOW = 4096
HOP = WINDOW // 2
HANN = tuple(
    0.5 - 0.5 * math.cos(2 * math.pi * n / (WINDOW - 1)) for n in range(WINDOW)
)


@dataclass(frozen=True, slots=True)
class Equalizer:
    bands_db: tuple[float, ...] = (0.0,) * 8
    master_db: float = 0.0
    channels: int = 3

    def __post_init__(self) -> None:
        channels_valid(self.channels)
        if not isinstance(self.bands_db, tuple) or len(self.bands_db) != 8:
            raise ValueError("Equalization requires eight band settings")
        for gain in (*self.bands_db, self.master_db):
            finite_range(gain, -24, 24, "Equalizer gain")


@dataclass(frozen=True, slots=True)
class NoiseProfile:
    left: tuple[float, ...]
    right: tuple[float, ...]
    sample_rate: int = 44_100
    window_frames: int = WINDOW
    window: str = "hann-symmetric"

    def __post_init__(self) -> None:
        if (
            self.sample_rate != 44_100
            or self.window_frames != WINDOW
            or self.window != "hann-symmetric"
        ):
            raise ValueError("The noise profile uses incompatible audio settings")
        for channel in (self.left, self.right):
            if not isinstance(channel, tuple) or len(channel) != WINDOW // 2 + 1:
                raise ValueError("The noise profile has the wrong number of bins")
            for magnitude in channel:
                finite_range(magnitude, 0, WINDOW, "Noise-profile magnitude")


@dataclass(frozen=True, slots=True)
class NoiseReduction:
    profile: NoiseProfile
    attenuation_db: float = 12.0
    threshold_dbfs: float = -64.0
    channels: int = 3

    def __post_init__(self) -> None:
        channels_valid(self.channels)
        if not isinstance(self.profile, NoiseProfile):
            raise ValueError("Capture a noise profile before reducing noise")
        finite_range(self.attenuation_db, 0, 24, "Noise attenuation")
        finite_range(self.threshold_dbfs, -120, 0, "Noise bypass threshold")


def _spectrum(fft: RealFFT, samples: array[int], channel: int) -> tuple[complex, ...]:
    windowed = tuple(samples[2 * n + channel] * HANN[n] / 32768 for n in range(WINDOW))
    return fft.forward(windowed)


def profile_noise(
    source: AudioSamples, region: SampleRange, cancel: CancellationToken
) -> NoiseProfile:
    validate_region(source, region)
    if region.frames < WINDOW:
        raise ValueError("Select at least 4096 frames of noise (about 93 ms)")

    fft = RealFFT(WINDOW)
    maxima = [[0.0] * (WINDOW // 2 + 1) for _ in range(2)]
    for first in range(region.start, region.end - WINDOW + 1, 128):
        samples = read(source, first, WINDOW, cancel)
        for channel in (0, 1):
            cancel.check()
            for index, value in enumerate(_spectrum(fft, samples, channel)):
                maxima[channel][index] = max(maxima[channel][index], abs(value))

    cancel.check()
    return NoiseProfile(left=tuple(maxima[0]), right=tuple(maxima[1]))


def _equalizer_gains(effect: Equalizer) -> tuple[float, ...]:
    knots = (0, 8, 16, 32, 64, 128, 256, 640, 1600, 2048)
    amplitudes = tuple(10 ** (db / 20) for db in effect.bands_db)
    endpoints = (amplitudes[0], *amplitudes, amplitudes[-1])
    master = 10 ** (effect.master_db / 20)
    gains = []
    segment = 0
    for bin_index in range(WINDOW // 2 + 1):
        while bin_index > knots[segment + 1]:
            segment += 1
        first, end = knots[segment : segment + 2]
        weight = (bin_index - first) / (end - first)
        gain = endpoints[segment] * (1 - weight) + endpoints[segment + 1] * weight
        gains.append(master * gain)
    return tuple(gains)


def _filtered_window(
    fft: RealFFT,
    samples: array[int],
    channel: int,
    effect: Equalizer | NoiseReduction,
    gains: tuple[float, ...] | None,
) -> tuple[float, ...]:
    spectrum = _spectrum(fft, samples, channel)
    if isinstance(effect, Equalizer):
        assert gains is not None
        filtered = tuple(
            value * gain for value, gain in zip(spectrum, gains, strict=True)
        )
    else:
        profile = effect.profile.left if channel == 0 else effect.profile.right
        floor = 10 ** (-effect.attenuation_db / 20)
        threshold = (WINDOW / 4) * 10 ** (effect.threshold_dbfs / 20)
        filtered_bins = []
        for value, noise in zip(spectrum, profile, strict=True):
            magnitude = abs(value)
            gain = 1.0
            if 0 < magnitude <= threshold:
                gain = max(floor, 1 - noise / magnitude)
            filtered_bins.append(value * gain)
        filtered = tuple(filtered_bins)

    return fft.inverse(filtered)


def render_filter(
    source: AudioSamples,
    region: SampleRange,
    effect: Equalizer | NoiseReduction,
    cancel: CancellationToken,
    chunk_frames: int,
) -> Iterator[bytes]:
    validate_region(source, region)
    validate_chunk(chunk_frames)
    fft = RealFFT(WINDOW)
    gains = _equalizer_gains(effect) if isinstance(effect, Equalizer) else None
    previous: dict[int, tuple[float, ...]] = {}
    for first in range(region.start - HOP, region.end, HOP):
        samples = context(source, first, WINDOW, cancel)
        processed: dict[int, tuple[float, ...]] = {}
        for channel in (0, 1):
            if effect.channels & (1 << channel):
                cancel.check()
                processed[channel] = _filtered_window(
                    fft, samples, channel, effect, gains
                )

        if first >= region.start:
            count = min(HOP, region.end - first)
            output = samples[: count * 2]
            for channel, values in processed.items():
                before = previous[channel]
                for index in range(count):
                    weight = HANN[index] + HANN[index + HOP]
                    value = (before[index + HOP] + values[index]) * 32768 / weight
                    output[index * 2 + channel] = rounded_sample(value)
            cancel.check()
            for offset in range(0, count, chunk_frames):
                cancel.check()
                yield encode(output[offset * 2 : min(count, offset + chunk_frames) * 2])
        previous = processed
