"""Length-preserving mixing of selected audio and a clipboard snapshot."""

from collections.abc import Iterator
from dataclasses import dataclass

import numpy as np

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.units import SampleRange
from openaudiocopy.core.spectral.model import AudioSamples, Progress

from .effect_samples import (
    blocks,
    channels_valid,
    finite_range,
    read,
    validate_chunk,
    validate_region,
)

_WEIGHT_SCALE = 32_768


@dataclass(frozen=True, slots=True)
class Mix:
    original_start: float = 0.5
    clipboard_start: float = 0.5
    original_end: float | None = None
    clipboard_end: float | None = None
    channels: int = 3

    def __post_init__(self) -> None:
        channels_valid(self.channels)
        finite_range(self.original_start, 0, 16, "Original level")
        finite_range(self.clipboard_start, 0, 16, "Clipboard level")
        if self.original_end is not None:
            finite_range(self.original_end, 0, 16, "Original ending level")
        if self.clipboard_end is not None:
            finite_range(self.clipboard_end, 0, 16, "Clipboard ending level")


def render_mix(
    source: AudioSamples,
    region: SampleRange,
    clipboard: AudioSamples,
    settings: Mix,
    cancel: CancellationToken,
    *,
    chunk_frames: int = 16_384,
    progress: Progress | None = None,
) -> Iterator[bytes]:
    """Render exactly the selection; a longer clipboard is cropped at its end.

    Levels use EAC's 15-bit integer weights and truncating sample arithmetic.
    Unlike its transfer loop, only selected frames and channels are changed.
    Linear ramps reach both requested endpoints; one frame uses the start level.
    """
    validate_region(source, region)
    validate_chunk(chunk_frames)
    if clipboard.frames < region.frames:
        raise ValueError("Clipboard audio is shorter than the mixing selection")

    original_end = settings.original_end
    if original_end is None:
        original_end = settings.original_start
    clipboard_end = settings.clipboard_end
    if clipboard_end is None:
        clipboard_end = settings.clipboard_start
    starts = np.array(
        [settings.original_start, settings.clipboard_start], dtype=np.float64
    )
    ends = np.array([original_end, clipboard_end], dtype=np.float64)
    first_weights = (starts * _WEIGHT_SCALE).astype(np.int64)
    last_weights = (ends * _WEIGHT_SCALE).astype(np.int64)
    denominator = max(1, region.frames - 1)
    if denominator > np.iinfo(np.int64).max // (16 * _WEIGHT_SCALE):
        raise ValueError("The mixing selection is too long")

    for first, count in blocks(region, chunk_frames):
        offset = first - region.start
        original = np.asarray(read(source, first, count, cancel), dtype=np.int64)
        incoming = np.asarray(read(clipboard, offset, count, cancel), dtype=np.int64)
        positions = np.arange(offset, offset + count, dtype=np.int64)
        weights = (
            (denominator - positions[:, None]) * first_weights
            + positions[:, None] * last_weights
        ) // denominator

        for channel in (0, 1):
            if not settings.channels & (1 << channel):
                continue
            mixed = (
                original[channel::2] * weights[:, 0]
                + incoming[channel::2] * weights[:, 1]
            )
            # Integer division truncates toward zero, matching EAC's mixed output.
            values = np.sign(mixed) * (np.abs(mixed) // _WEIGHT_SCALE)
            original[channel::2] = np.clip(values, -32_768, 32_767)

        cancel.check()
        yield original.astype("<i2").tobytes()
        if progress is not None:
            progress(offset + count, region.frames)
        cancel.check()
