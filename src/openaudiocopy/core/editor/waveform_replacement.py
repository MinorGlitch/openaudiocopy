"""Replace a short damaged passage with fitted nearby waveform continuations."""

from collections.abc import Iterator
from dataclasses import dataclass

import numpy as np
import numpy.typing as npt

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.units import SampleRange
from openaudiocopy.core.spectral.model import AudioSamples

from .effect_samples import channels_valid, read, validate_chunk, validate_region

CONTEXT_FRAMES = 32_768
MAX_SELECTION_FRAMES = 2032
MIN_GAIN = 0.25
MAX_GAIN = 4.0
CANDIDATE_BATCH = 64
type Floats = npt.NDArray[np.float64]


@dataclass(frozen=True, slots=True)
class ReplaceFrequencies:
    """EAC's menu name for waveform replacement, not an FFT-bin edit."""

    channels: int = 3

    def __post_init__(self) -> None:
        channels_valid(self.channels)


@dataclass(frozen=True, slots=True)
class _Match:
    first: int
    dc: float
    start_gain: float
    gain_step: float
    score: float


def _fits(reference: Floats, candidates: Floats, following: int) -> tuple[Floats, ...]:
    """Fit a DC difference and gain trend separately for each candidate/channel."""
    count = len(reference)
    rows = len(candidates)
    positions = np.arange(count, dtype=np.float64)
    dc = np.trunc((reference.sum() - candidates.sum(axis=1)) / count)
    corrected = candidates + dc[:, None]
    gains = np.ones(rows, dtype=np.float64)
    slopes = np.zeros(rows, dtype=np.float64)
    resolved = np.zeros(rows, dtype=np.bool_)

    # Constants need no ratio fit. This also handles silence without division by
    # zero or allowing a missing fit to synthesize a zero-amplitude continuation.
    constant = (np.ptp(corrected, axis=1) == 0) & (np.ptp(reference) == 0)
    resolved |= constant
    for threshold in (100, 10, 1, 0):
        valid = (np.abs(corrected) > threshold) & (np.abs(reference) > threshold)
        left = valid[:, : count // 2]
        right = valid[:, count // 2 :]
        left_count = left.sum(axis=1)
        right_count = right.sum(axis=1)
        ready = ~resolved & (left_count >= 5) & (right_count >= 5)
        if not np.any(ready):
            continue

        ratios = np.divide(
            reference, corrected, out=np.zeros_like(corrected), where=valid
        )
        mean_left = ratios[:, : count // 2].sum(axis=1) / np.maximum(left_count, 1)
        mean_right = ratios[:, count // 2 :].sum(axis=1) / np.maximum(right_count, 1)
        position_left = (left * positions[: count // 2]).sum(axis=1) / np.maximum(
            left_count, 1
        )
        position_right = (right * positions[count // 2 :]).sum(axis=1) / np.maximum(
            right_count, 1
        )
        slope = (mean_right - mean_left) / np.maximum(position_right - position_left, 1)
        slopes[ready] = slope[ready]
        gains[ready] = (mean_left - slope * position_left)[ready]
        resolved |= ready

    # A fit must remain bounded through its whole predicted continuation. It
    # cannot introduce polarity inversion or an arbitrarily large gain ramp.
    final_gain = gains + slopes * (count + following - 1)
    stable = resolved & (gains >= MIN_GAIN) & (gains <= MAX_GAIN)
    stable &= (final_gain >= MIN_GAIN) & (final_gain <= MAX_GAIN)
    predicted = np.trunc(corrected * (gains[:, None] + slopes[:, None] * positions))
    scores = np.abs(predicted - reference).sum(axis=1)
    scores[~stable] = np.inf
    return dc, gains, slopes, scores


def _continuation(
    context: Floats, count: int, following: int, cancel: CancellationToken
) -> Floats:
    reference = context[-count:]
    windows = np.lib.stride_tricks.sliding_window_view(context, count)
    best: _Match | None = None
    # Descending search retains the closest match on equal scores. Every
    # candidate and its continuation lie before the missing passage.
    for last in range(len(context) - 2 * count, -1, -CANDIDATE_BATCH):
        cancel.check()
        positions = np.arange(last, max(-1, last - CANDIDATE_BATCH), -1)
        candidates = np.asarray(windows[positions], dtype=np.float64)
        dc, gains, slopes, scores = _fits(reference, candidates, following)
        winner = int(np.argmin(scores))
        if np.isfinite(scores[winner]) and (
            best is None or scores[winner] < best.score
        ):
            best = _Match(
                first=int(positions[winner]),
                dc=float(dc[winner]),
                start_gain=float(gains[winner]),
                gain_step=float(slopes[winner]),
                score=float(scores[winner]),
            )
            if best.score == 0:
                break

    cancel.check()
    if best is None:
        raise ValueError("No stable nearby waveform match; choose another selection")
    continuation = context[best.first + count : best.first + count + following]
    positions = np.arange(count, count + following, dtype=np.float64)
    return (continuation + best.dc) * (best.start_gain + positions * best.gain_step)


def render_replacement(
    source: AudioSamples,
    region: SampleRange,
    effect: ReplaceFrequencies,
    cancel: CancellationToken,
    chunk_frames: int,
) -> Iterator[bytes]:
    validate_region(source, region)
    validate_chunk(chunk_frames)
    cancel.check()
    if region.frames > MAX_SELECTION_FRAMES:
        raise ValueError("Waveform replacement accepts at most 2032 samples")

    count = max(256, 1 << (region.frames + 15).bit_length())
    if region.start < 2 * count or source.frames - region.end < 2 * count:
        raise ValueError("Waveform replacement needs more audio on both sides")
    left_count = min(CONTEXT_FRAMES, region.start)
    right_count = min(CONTEXT_FRAMES, source.frames - region.end)
    left = np.asarray(
        read(source, region.start - left_count, left_count, cancel), dtype=np.float64
    )
    right = np.asarray(read(source, region.end, right_count, cancel), dtype=np.float64)
    left = left.reshape(left_count, 2)
    right = right.reshape(right_count, 2)[::-1]
    output = np.asarray(
        read(source, region.start, region.frames, cancel), dtype=np.int64
    )
    output = output.reshape(region.frames, 2)

    position = (np.arange(region.frames, dtype=np.float64) + 1) / (region.frames + 1)
    weight = (1 - np.cos(np.pi * position)) / 2
    for channel in (0, 1):
        if effect.channels & (1 << channel):
            before = _continuation(left[:, channel], count, region.frames, cancel)
            after = _continuation(right[:, channel], count, region.frames, cancel)[::-1]
            result = before + (after - before) * weight
            output[:, channel] = np.clip(np.trunc(result), -32768, 32767).astype(
                np.int64
            )

    pcm = output.astype("<i2").tobytes()
    for offset in range(0, len(pcm), chunk_frames * 4):
        cancel.check()
        yield pcm[offset : offset + chunk_frames * 4]
