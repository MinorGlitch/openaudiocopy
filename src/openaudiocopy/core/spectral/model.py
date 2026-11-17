"""Coordinates and immutable results for stereo CD-audio analysis."""

import math
import struct
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from openaudiocopy.core.control import CancellationToken

from .coordinates import OverviewLayout, peak_frame_range

SAMPLE_RATE = 44_100
Progress = Callable[[int, int], None]


class AudioSamples(Protocol):
    @property
    def frames(self) -> int: ...

    def read(self, start: int, count: int, cancel: CancellationToken) -> bytes: ...


@dataclass(frozen=True)
class SpectralSettings:
    window_frames: int = 2048
    hop_frames: int = 512

    def __post_init__(self) -> None:
        window = self.window_frames
        if type(window) is not int or not 256 <= window <= 16384:
            raise ValueError("Spectral window must contain 256 to 16384 frames")
        if window & (window - 1):
            raise ValueError("Spectral window must be a power of two")
        if type(self.hop_frames) is not int or not 1 <= self.hop_frames <= window // 2:
            raise ValueError(
                "Spectral windows must overlap by at least half their length"
            )

    @property
    def bins(self) -> int:
        return self.window_frames // 2 + 1

    @property
    def bin_hz(self) -> float:
        return SAMPLE_RATE / self.window_frames

    def column_count(self, frames: int) -> int:
        """Number of window centers strictly inside a document of this length."""
        if frames < 0:
            raise ValueError("Audio length cannot be negative")
        return (frames + self.hop_frames - 1) // self.hop_frames


TRANSIENT = SpectralSettings(window_frames=512, hop_frames=128)
BALANCED = SpectralSettings()
FREQUENCY = SpectralSettings(window_frames=8192, hop_frames=2048)


class Spectrum(Protocol):
    @property
    def settings(self) -> SpectralSettings: ...

    @property
    def columns(self) -> int: ...

    @property
    def channels(self) -> tuple[bytes, bytes]: ...

    @property
    def bins(self) -> int: ...

    @property
    def bin_hz(self) -> float: ...


def _validate_channels(channels: tuple[bytes, bytes], columns: int, bins: int) -> None:
    if not 1 <= columns <= 2048:
        raise ValueError("A spectrum must contain 1 to 2048 columns")
    if len(channels) != 2 or any(
        not isinstance(channel, bytes) or len(channel) != columns * bins * 4
        for channel in channels
    ):
        raise ValueError("Spectral channels must contain little-endian float32 bins")


@dataclass(frozen=True)
class SpectralTile:
    settings: SpectralSettings
    first_column: int
    columns: int
    channels: tuple[bytes, bytes]

    def __post_init__(self) -> None:
        if self.first_column < 0:
            raise ValueError("Spectral columns cannot begin before the document")
        _validate_channels(self.channels, self.columns, self.bins)

    @property
    def bins(self) -> int:
        return self.settings.bins

    @property
    def bin_hz(self) -> float:
        return self.settings.bin_hz

    def center_frame(self, column: int) -> int:
        if not 0 <= column < self.columns:
            raise IndexError("Spectral column is outside this tile")
        return (self.first_column + column) * self.settings.hop_frames

    def value(self, channel: int, column: int, bin_index: int) -> float:
        return spectral_value(self, channel, column, bin_index)


@dataclass(frozen=True)
class SpectralOverview:
    settings: SpectralSettings
    first_frame: int
    frames: int
    first_column: int
    window_columns: int
    columns: int
    channels: tuple[bytes, bytes]

    def __post_init__(self) -> None:
        if self.first_frame < 0 or self.frames < 1 or self.first_column < 0:
            raise ValueError("Invalid spectral overview interval")
        if self.window_columns < self.columns:
            raise ValueError("An overview column requires at least one window")
        _validate_channels(self.channels, self.columns, self.bins)

    @property
    def bins(self) -> int:
        return self.settings.bins

    @property
    def bin_hz(self) -> float:
        return self.settings.bin_hz

    def _layout(self) -> OverviewLayout:
        return OverviewLayout(
            first_frame=self.first_frame,
            frames=self.frames,
            first_column=self.first_column,
            window_columns=self.window_columns,
            columns=self.columns,
            hop_frames=self.settings.hop_frames,
        )

    def window_range(self, column: int) -> tuple[int, int]:
        """Half-open absolute window-column interval averaged into this column."""
        return self._layout().window_range(column)

    def frame_range(self, column: int) -> tuple[float, float]:
        """Exact display-cell edges, clipped to the requested view interval."""
        return self._layout().frame_range(column)

    def value(self, channel: int, column: int, bin_index: int) -> float:
        return spectral_value(self, channel, column, bin_index)


def spectral_value(
    spectrum: Spectrum, channel: int, column: int, bin_index: int
) -> float:
    if channel not in (0, 1):
        raise IndexError("Spectral channel must be left (0) or right (1)")
    if not 0 <= column < spectrum.columns or not 0 <= bin_index < spectrum.bins:
        raise IndexError("Spectral value is outside this result")
    offset = (column * spectrum.bins + bin_index) * 4
    return struct.unpack_from("<f", spectrum.channels[channel], offset)[0]


@dataclass(frozen=True)
class PeakEnvelope:
    first_frame: int
    frames: int
    columns: int
    left: tuple[tuple[int, int], ...]
    right: tuple[tuple[int, int], ...]

    def frame_range(self, column: int) -> tuple[int, int]:
        return peak_frame_range(self.first_frame, self.frames, self.columns, column)


@dataclass(frozen=True)
class SpectralStrip:
    settings: SpectralSettings
    first_display_column: int
    total_display_columns: int
    columns: int
    channels: tuple[bytes, bytes]
    frame_ranges: tuple[tuple[float, float], ...]
    averaged: bool

    def __post_init__(self) -> None:
        _validate_strip(
            self.first_display_column, self.columns, self.total_display_columns
        )
        _validate_channels(self.channels, self.columns, self.bins)
        if (
            not isinstance(self.frame_ranges, tuple)
            or len(self.frame_ranges) != self.columns
        ):
            raise ValueError("A spectral strip needs one frame interval per column")
        previous_end = None
        for first, end in self.frame_ranges:
            if (
                not math.isfinite(first)
                or not math.isfinite(end)
                or not 0 <= first < end
            ):
                raise ValueError("Invalid spectral strip frame interval")
            if previous_end is not None and first != previous_end:
                raise ValueError("Spectral strip frame intervals must be contiguous")
            previous_end = end

    @property
    def bins(self) -> int:
        return self.settings.bins

    @property
    def bin_hz(self) -> float:
        return self.settings.bin_hz

    def frame_range(self, column: int) -> tuple[float, float]:
        if not 0 <= column < self.columns:
            raise IndexError("Spectral column is outside this strip")
        return self.frame_ranges[column]

    def value(self, channel: int, column: int, bin_index: int) -> float:
        return spectral_value(self, channel, column, bin_index)


@dataclass(frozen=True)
class PeakStrip:
    first_frame: int
    frames: int
    total_columns: int
    first_column: int
    columns: int
    left: tuple[tuple[int, int], ...]
    right: tuple[tuple[int, int], ...]

    def __post_init__(self) -> None:
        _validate_strip(self.first_column, self.columns, self.total_columns)
        if self.first_frame < 0 or self.frames < self.total_columns:
            raise ValueError("Invalid waveform strip interval")
        if len(self.left) != self.columns or len(self.right) != self.columns:
            raise ValueError("A waveform strip needs two complete channel envelopes")

    def frame_range(self, column: int) -> tuple[int, int]:
        if not 0 <= column < self.columns:
            raise IndexError("Waveform column is outside this strip")
        return peak_frame_range(
            self.first_frame,
            self.frames,
            self.total_columns,
            self.first_column + column,
        )


def _validate_strip(first: int, columns: int, total: int) -> None:
    if not 1 <= total <= 2048 or not 1 <= columns <= 256:
        raise ValueError("Invalid analysis strip dimensions")
    if first < 0 or first + columns > total:
        raise ValueError("Analysis strip extends beyond the requested view")
