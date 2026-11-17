"""Portable spectral and waveform analysis of immutable stereo audio sources."""

from .analysis import (
    analyze_overview,
    analyze_peaks,
    analyze_tile,
    iter_overview,
    iter_peaks,
)
from .frequency import FrequencyScale
from .model import (
    BALANCED,
    FREQUENCY,
    TRANSIENT,
    AudioSamples,
    PeakEnvelope,
    PeakStrip,
    SpectralOverview,
    SpectralSettings,
    SpectralStrip,
    SpectralTile,
    Spectrum,
)
from .palette import sox_palette
from .raster import SpectralImage, rasterize

__all__ = [
    "BALANCED",
    "FREQUENCY",
    "TRANSIENT",
    "AudioSamples",
    "FrequencyScale",
    "PeakEnvelope",
    "PeakStrip",
    "SpectralImage",
    "SpectralOverview",
    "SpectralSettings",
    "SpectralStrip",
    "SpectralTile",
    "Spectrum",
    "analyze_overview",
    "analyze_peaks",
    "analyze_tile",
    "iter_overview",
    "iter_peaks",
    "rasterize",
    "sox_palette",
]
