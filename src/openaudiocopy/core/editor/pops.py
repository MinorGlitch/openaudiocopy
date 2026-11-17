"""Locate short spectral rises and falls for inspection, without changing audio."""

import math
from dataclasses import dataclass

from openaudiocopy_kernels import PopBands

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.spectral.model import AudioSamples

from .effect_samples import channels_valid, finite_range, validate_region

WINDOW = 256
HOP = 128
HANN = tuple(
    0.5 - 0.5 * math.cos(2 * math.pi * n / (WINDOW - 1)) for n in range(WINDOW)
)


@dataclass(frozen=True, slots=True)
class Pop:
    region: SampleRange
    channel: int


class _Bands:
    def __init__(self, source: AudioSamples, cancel: CancellationToken) -> None:
        self.source = source
        self.cancel = cancel
        self.transform = PopBands(HANN)
        self.first = 0
        self.pcm = b""

    def at(self, first: int, channel: int) -> tuple[float, ...]:
        self.cancel.check()
        if first + WINDOW <= 0 or first >= self.source.frames:
            return (-84.0,) * 4
        if not self.first <= first < first + WINDOW <= self.first + len(self.pcm) // 4:
            self._read(first)

        return self.transform.levels(self.pcm, first - self.first, channel)

    def _read(self, first: int) -> None:
        # Keep the nearby backward/forward candidate probes in the same bounded
        # block. Only the document edges are zero-extended, never a short read.
        self.first = max(-WINDOW, first - 1024)
        end = min(self.source.frames + WINDOW, self.first + 16384)
        read_first = max(0, self.first)
        read_end = min(self.source.frames, end)
        pcm = self.source.read(read_first, read_end - read_first, self.cancel)
        if len(pcm) != (read_end - read_first) * 4:
            raise ValueError("Audio source returned an incomplete stereo PCM block")
        self.cancel.check()

        self.pcm = (
            bytes((read_first - self.first) * 4) + pcm + bytes((end - read_end) * 4)
        )


def _candidate(
    analysis: _Bands,
    position: int,
    channel: int,
    levels: tuple[float, ...],
    selected: tuple[int, ...],
    sensitivity: float,
    maximum_frames: int,
) -> tuple[int, int] | None:
    left = position - HOP
    before = levels
    previous = tuple(value + 1 for value in before)
    for _ in range(128):
        if left < 8 or not any(before[band] < previous[band] for band in selected):
            break
        previous = before
        left -= 8
        before = analysis.at(left, channel)
    before = previous

    rise = analysis.at(left + WINDOW, channel)
    rising = tuple(band for band in selected if rise[band] > before[band] + sensitivity)
    if not rising:
        return None
    right = left + WINDOW
    falling: tuple[int, ...] = ()
    after = rise
    for _ in range(maximum_frames // 8 + 5):
        right += 8
        after = analysis.at(right, channel)
        falling = tuple(
            band for band in rising if after[band] < (before[band] + rise[band]) / 2
        )
        if falling:
            break
    if not falling:
        return None

    previous = tuple(value + 1 for value in after)
    for _ in range(32):
        if not any(after[band] < previous[band] for band in falling):
            break
        previous = after
        right += 8
        after = analysis.at(right, channel)
    first = left + WINDOW
    if right - first >= maximum_frames:
        return None
    return first - 4, right + 8


def find_pops(
    source: AudioSamples,
    region: SampleRange,
    cancel: CancellationToken,
    *,
    sensitivity_db: float = 6.0,
    maximum_frames: int = 512,
    channels: int = 3,
    maximum_results: int = 10_000,
) -> tuple[Pop, ...]:
    validate_region(source, region)
    channels_valid(channels)
    finite_range(sensitivity_db, 0, 24, "Pop sensitivity")
    if type(maximum_frames) is not int or not 8 <= maximum_frames <= 1024:
        raise ValueError("Maximum pop length must be between 8 and 1024 frames")
    if type(maximum_results) is not int or not 1 <= maximum_results <= 10_000:
        raise ValueError("Pop result limit must be between 1 and 10000")

    analysis = _Bands(source, cancel)
    prior: dict[int, tuple[float, ...]] = {}
    suppressed: set[int] = set()
    results = []
    for position in range(region.start, region.end - WINDOW + 1, HOP):
        cancel.check()
        for channel in (0, 1):
            if not channels & (1 << channel):
                continue
            levels = analysis.at(position, channel)
            previous = prior.get(channel)
            prior[channel] = levels
            if channel in suppressed:
                suppressed.remove(channel)
                continue
            if previous is None:
                continue
            selected = tuple(
                band
                for band in range(4)
                if levels[band] > previous[band] + sensitivity_db / 2
            )
            if not selected:
                continue
            candidate = _candidate(
                analysis,
                position,
                channel,
                levels,
                selected,
                sensitivity_db,
                maximum_frames,
            )
            if candidate is None:
                continue
            first, end = max(region.start, candidate[0]), min(region.end, candidate[1])
            if first >= end:
                continue
            if len(results) == maximum_results:
                raise ValueError("Too many suspected pops; choose a shorter selection")
            results.append(
                Pop(
                    SampleRange(SampleFramePosition(first), SampleFramePosition(end)),
                    channel=channel,
                )
            )
            suppressed.add(channel)

    cancel.check()
    return tuple(
        sorted(results, key=lambda result: (result.region.start, result.channel))
    )
