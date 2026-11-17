"""Shared frequency coordinates for spectral pixels and their axis labels."""

import math
from typing import Literal

from .model import SAMPLE_RATE

FrequencyScale = Literal["linear", "log", "mel"]
NYQUIST = SAMPLE_RATE / 2


def frequency_at_fraction(
    fraction: float, scale: FrequencyScale, minimum_hz: float = 20.0
) -> float:
    """Map a low-to-high display fraction to Hz; Mel uses the HTK formula."""
    if scale == "linear":
        return fraction * NYQUIST
    if scale == "log":
        return minimum_hz * (NYQUIST / minimum_hz) ** fraction
    if scale == "mel":
        return 700.0 * math.expm1(fraction * math.log1p(NYQUIST / 700.0))
    raise ValueError("Unknown spectrogram frequency scale")


def frequency_fraction(
    hz: float, scale: FrequencyScale, minimum_hz: float = 20.0
) -> float:
    """Map Hz to the same low-to-high coordinates used by the spectral pixels."""
    if scale == "linear":
        return hz / NYQUIST
    if scale == "log":
        return math.log(hz / minimum_hz) / math.log(NYQUIST / minimum_hz)
    if scale == "mel":
        return math.log1p(hz / 700.0) / math.log1p(NYQUIST / 700.0)
    raise ValueError("Unknown spectrogram frequency scale")
