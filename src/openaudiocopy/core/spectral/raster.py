"""Plain RGB rendering; Qt owns labels, selection and view navigation."""

import math
import sys
from array import array
from dataclasses import dataclass

from openaudiocopy.core.control import CancellationToken

from .frequency import FrequencyScale, frequency_at_fraction
from .model import SAMPLE_RATE, Spectrum
from .palette import sox_palette


@dataclass(frozen=True)
class SpectralImage:
    width: int
    height: int
    stride: int
    rgb: bytes
    channel_height: int
    frequency_scale: FrequencyScale
    minimum_hz: float
    maximum_hz: float
    floor_db: float
    ceiling_db: float

    def frequency_at_row(self, row: int) -> float:
        """Frequency at a row center within either channel (high to low)."""
        if not 0 <= row < self.channel_height:
            raise IndexError("Frequency row is outside this channel")
        fraction = 1 - row / max(1, self.channel_height - 1)
        return frequency_at_fraction(fraction, self.frequency_scale, self.minimum_hz)


def _row_bins(
    spectrum: Spectrum,
    height: int,
    scale: FrequencyScale,
    minimum: float,
) -> tuple[tuple[int, int], ...]:
    lowest_bin = 1 if scale == "log" else 0
    if height == 1:
        return ((lowest_bin, spectrum.bins),)

    ranges = []
    for row in range(height):
        low = frequency_at_fraction(
            max(0, 1 - (row + 0.5) / (height - 1)), scale, minimum
        )
        high = frequency_at_fraction(
            min(1, 1 - (row - 0.5) / (height - 1)), scale, minimum
        )
        first = max(lowest_bin, math.ceil(low / spectrum.bin_hz - 0.5))
        end = min(spectrum.bins, math.floor(high / spectrum.bin_hz + 0.5) + 1)
        ranges.append((min(first, spectrum.bins - 1), max(first + 1, end)))
    return tuple(ranges)


def rasterize(
    spectrum: Spectrum,
    channel_height: int,
    *,
    frequency_scale: FrequencyScale = "linear",
    minimum_hz: float = 20.0,
    floor_db: float = -120.0,
    ceiling_db: float = 0.0,
    cancel: CancellationToken | None = None,
) -> SpectralImage:
    if not 1 <= channel_height <= 2048:
        raise ValueError("Spectrogram channel height must be 1 to 2048 pixels")
    if frequency_scale not in ("linear", "log", "mel"):
        raise ValueError("Unknown spectrogram frequency scale")
    if not math.isfinite(minimum_hz) or not 0 < minimum_hz < SAMPLE_RATE / 2:
        raise ValueError("Minimum log frequency must lie below Nyquist")
    if not math.isfinite(floor_db) or not math.isfinite(ceiling_db):
        raise ValueError("Spectrogram levels must be finite")
    if not -200 <= floor_db < ceiling_db <= 20:
        raise ValueError("Spectrogram level range must lie within -200 to +20 dBFS")

    colours = tuple(bytes(colour) for colour in sox_palette())
    rows = _row_bins(spectrum, channel_height, frequency_scale, minimum_hz)
    stride = spectrum.columns * 3
    image = bytearray(stride * channel_height * 2)
    level_range = ceiling_db - floor_db
    for channel_index, channel in enumerate(spectrum.channels):
        values = array("f")
        values.frombytes(channel)
        if sys.byteorder != "little":
            values.byteswap()
        for column in range(spectrum.columns):
            if cancel is not None:
                cancel.check()
            base = column * spectrum.bins
            for row, (first, end) in enumerate(rows):
                # Preserve narrow tones when several frequency bins share a pixel.
                level = max(values[base + first : base + end])
                if not math.isfinite(level):
                    raise ValueError("Spectral result contains a nonfinite level")
                if level < floor_db:
                    colour = 0
                elif level >= ceiling_db:
                    colour = len(colours) - 1
                else:
                    fraction = (level - floor_db) / level_range
                    colour = 1 + int(fraction * (len(colours) - 2))
                offset = (channel_index * channel_height + row) * stride + column * 3
                image[offset : offset + 3] = colours[colour]

    return SpectralImage(
        width=spectrum.columns,
        height=channel_height * 2,
        stride=stride,
        rgb=bytes(image),
        channel_height=channel_height,
        frequency_scale=frequency_scale,
        minimum_hz=minimum_hz if frequency_scale == "log" else 0.0,
        maximum_hz=SAMPLE_RATE / 2,
        floor_db=floor_db,
        ceiling_db=ceiling_db,
    )
