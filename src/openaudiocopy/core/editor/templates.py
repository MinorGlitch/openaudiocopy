"""Find clipboard audio near a selection, then prepare an exact-sized overwrite."""

from collections.abc import Iterator
from dataclasses import dataclass

import numpy as np

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.spectral.model import AudioSamples, Progress

from .effect_samples import (
    MAX_CHUNK_FRAMES,
    blocks,
    channels_valid,
    encode,
    read,
    validate_chunk,
    validate_region,
)

REFERENCE_FRAMES = 4096
SEARCH_MARGIN = 1024


@dataclass(frozen=True, slots=True)
class TemplateMatch:
    region: SampleRange
    score: int
    compared_frames: int
    channels: int
    tied_positions: int

    @property
    def ambiguous(self) -> bool:
        return self.tied_positions > 1


def search_template(
    source: AudioSamples,
    template: AudioSamples,
    selection: SampleRange,
    cancel: CancellationToken,
    *,
    channels: int = 3,
    margin: int = SEARCH_MARGIN,
    chunk_frames: int = 1024,
    progress: Progress | None = None,
) -> TemplateMatch | None:
    """Return the earliest minimum-error placement and the number of tied minima.

    EAC's clipboard is both the search reference and replacement, not a pair of
    separate search/replace clips. Its score uses at most 4096 initial frames.
    A zero-length selection searches around its cursor. Every admitted placement
    must fit the entire template in the document. Nothing is changed by searching.
    """
    channels_valid(channels)
    validate_chunk(chunk_frames)
    if not 0 <= selection.start <= selection.end <= source.frames:
        raise ValueError("Choose a search interval inside the audio")
    if type(margin) is not int or margin < 0:
        raise ValueError("Search margin must be a nonnegative frame count")
    if template.frames < 1:
        raise ValueError("Copy some audio before searching")
    cancel.check()

    requested_end = selection.end
    if not selection.frames:
        requested_end = selection.start + template.frames
    first = max(0, selection.start - margin)
    last = min(
        source.frames - template.frames, requested_end - template.frames + margin
    )
    if first > last:
        return None

    compared = min(template.frames, REFERENCE_FRAMES)
    reference = np.asarray(read(template, 0, compared, cancel), dtype=np.int64)
    reference = reference.reshape(-1, 2)
    chunk_frames = min(chunk_frames, MAX_CHUNK_FRAMES - compared + 1)
    total = last - first + 1
    best_score: int | None = None
    best_position = first
    ties = 0

    for position in range(first, last + 1, chunk_frames):
        candidates = min(chunk_frames, last + 1 - position)
        audio = np.asarray(
            read(source, position, candidates + compared - 1, cancel), dtype=np.int64
        ).reshape(-1, 2)
        scores = np.zeros(candidates, dtype=np.int64)
        for channel in (0, 1):
            cancel.check()
            if not channels & (1 << channel):
                continue
            samples = audio[:, channel]
            pattern = reference[:, channel]
            energy = np.concatenate(([0], np.cumsum(samples * samples)))
            # Every product and sum is an exact integer below 2**53. Float64
            # correlation therefore preserves the squared-error score exactly,
            # while NumPy performs this bounded CPU work outside Python loops.
            correlation = np.correlate(
                samples.astype(np.float64), pattern.astype(np.float64), mode="valid"
            ).astype(np.int64)
            scores += (
                energy[compared:]
                - energy[:-compared]
                + int(np.dot(pattern, pattern))
                - 2 * correlation
            )
        cancel.check()

        local_score = int(scores.min())
        local_ties = int(np.count_nonzero(scores == local_score))
        if best_score is None or local_score < best_score:
            best_score = local_score
            best_position = position + int(scores.argmin())
            ties = local_ties
        elif local_score == best_score:
            ties += local_ties
        if progress is not None:
            progress(position - first + candidates, total)
        cancel.check()

    assert best_score is not None
    return TemplateMatch(
        region=SampleRange(
            SampleFramePosition(best_position),
            SampleFramePosition(best_position + template.frames),
        ),
        score=best_score,
        compared_frames=compared,
        channels=channels,
        tied_positions=ties,
    )


def render_replacement(
    source: AudioSamples,
    region: SampleRange,
    replacement: AudioSamples,
    cancel: CancellationToken,
    *,
    source_start: int = 0,
    channels: int = 3,
    chunk_frames: int = 16_384,
) -> Iterator[bytes]:
    """Overwrite selected channels without moving audio or changing its length."""
    validate_region(source, region)
    validate_chunk(chunk_frames)
    channels_valid(channels)
    if (
        type(source_start) is not int
        or source_start < 0
        or source_start + region.frames > replacement.frames
    ):
        raise ValueError("Replacement audio does not cover the selected interval")

    for first, count in blocks(region, chunk_frames):
        incoming = read(replacement, source_start + first - region.start, count, cancel)
        if channels == 3:
            result = incoming
        else:
            result = read(source, first, count, cancel)
            channel = 0 if channels == 1 else 1
            result[channel::2] = incoming[channel::2]
        cancel.check()
        yield encode(result)
        cancel.check()
