"""Conservative click repair and interpolation over unchanged stereo audio."""

from collections.abc import Iterator
from dataclasses import dataclass

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.units import SampleRange
from openaudiocopy.core.spectral.model import AudioSamples

from .effect_samples import (
    SampleCache,
    blocks,
    channels_valid,
    encode,
    read,
    trunc_div,
)
from .pops import Pop as Pop
from .pops import find_pops as find_pops

MIN_GLITCH_SENSITIVITY = 10
MAX_GLITCH_SENSITIVITY = 10_000


@dataclass(frozen=True, slots=True)
class Interpolate:
    channels: int = 3

    def __post_init__(self) -> None:
        channels_valid(self.channels)


@dataclass(frozen=True, slots=True)
class GlitchRepair:
    sensitivity: int = 1024
    channels: int = 3

    def __post_init__(self) -> None:
        channels_valid(self.channels)
        if (
            type(self.sensitivity) is not int
            or not MIN_GLITCH_SENSITIVITY <= self.sensitivity <= MAX_GLITCH_SENSITIVITY
        ):
            raise ValueError(
                f"Glitch sensitivity must be between {MIN_GLITCH_SENSITIVITY} "
                f"and {MAX_GLITCH_SENSITIVITY}"
            )


def render_interpolation(
    source: AudioSamples,
    region: SampleRange,
    effect: Interpolate,
    cancel: CancellationToken,
    chunk_frames: int,
) -> Iterator[bytes]:
    if region.start == 0 or region.end == source.frames:
        raise ValueError(
            "Interpolation needs an audio frame on each side of the selection"
        )

    left = read(source, region.start - 1, 1, cancel)
    right = read(source, region.end, 1, cancel)
    denominator = region.frames + 1
    for first, count in blocks(region, chunk_frames):
        samples = read(source, first, count, cancel)
        for index in range(count):
            position = first + index - region.start + 1
            for channel in (0, 1):
                if effect.channels & (1 << channel):
                    numerator = (denominator - position) * left[
                        channel
                    ] + position * right[channel]
                    samples[index * 2 + channel] = trunc_div(numerator, denominator)
        cancel.check()
        yield encode(samples)


def _is_glitch(cache: SampleCache, first: int, channel: int, sensitivity: int) -> bool:
    x0, x1, x2, x3, x4 = (cache.sample(first + offset, channel) for offset in range(5))
    prediction = trunc_div(2 * x1 + 2 * x3 - trunc_div(x0, 2) - trunc_div(x4, 2), 3)
    threshold = (abs(x0) + abs(x1) + abs(x3) + abs(x4)) // 2 + sensitivity
    return abs(prediction - x2) > threshold


@dataclass(frozen=True, slots=True)
class _Repair:
    left_frame: int
    right_frame: int
    left_sample: int
    right_sample: int


def _repairs(
    source: AudioSamples,
    region: SampleRange,
    effect: GlitchRepair,
    channel: int,
    cancel: CancellationToken,
) -> Iterator[_Repair]:
    cache = SampleCache(source, cancel)
    first = region.start
    while first + 5 <= region.end:
        if first % 256 == 0:
            cancel.check()
        if not _is_glitch(cache, first, channel, effect.sensitivity):
            first += 1
            continue

        left = first
        left_sample = cache.sample(left, channel)
        clean_windows = 0
        first += 1
        while first + 5 <= region.end:
            if first % 256 == 0:
                cancel.check()
            if _is_glitch(cache, first, channel, effect.sensitivity):
                clean_windows = 0
            else:
                clean_windows += 1
            if clean_windows == 3:
                right = first + 3
                yield _Repair(
                    left_frame=left,
                    right_frame=right,
                    left_sample=left_sample,
                    right_sample=cache.sample(right, channel),
                )
                # Start after the completed run. Re-reading already repaired PCM
                # would make later decisions depend on processing chunk size.
                first = right
                break
            first += 1


def render_glitch_repair(
    source: AudioSamples,
    region: SampleRange,
    effect: GlitchRepair,
    cancel: CancellationToken,
    chunk_frames: int,
) -> Iterator[bytes]:
    streams = {
        channel: _repairs(source, region, effect, channel, cancel)
        for channel in (0, 1)
        if effect.channels & (1 << channel)
    }
    current = {channel: next(stream, None) for channel, stream in streams.items()}
    for first, count in blocks(region, chunk_frames):
        samples = read(source, first, count, cancel)
        for channel, stream in streams.items():
            repair = current[channel]
            while repair is not None and repair.left_frame < first + count - 1:
                begin = max(first, repair.left_frame + 1)
                end = min(first + count, repair.right_frame)
                for frame in range(begin, end):
                    numerator = (frame - repair.left_frame) * (
                        repair.right_sample - repair.left_sample
                    )
                    value = repair.left_sample + trunc_div(
                        numerator, repair.right_frame - repair.left_frame
                    )
                    samples[(frame - first) * 2 + channel] = value
                if repair.right_frame >= first + count:
                    break
                repair = next(stream, None)
            current[channel] = repair
        cancel.check()
        yield encode(samples)
