"""Known colour levels, channel layout and frequency coordinates."""

import math
import struct

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.spectral import (
    SpectralSettings,
    SpectralTile,
    rasterize,
    sox_palette,
)


def flat_tile(left: float, right: float, columns: int = 3) -> SpectralTile:
    settings = SpectralSettings(window_frames=256, hop_frames=64)
    return SpectralTile(
        settings=settings,
        first_column=0,
        columns=columns,
        channels=(
            struct.pack("<f", left) * settings.bins * columns,
            struct.pack("<f", right) * settings.bins * columns,
        ),
    )


def test_sox_default_palette_known_entries() -> None:
    palette = sox_palette()
    assert len(palette) == 251
    assert palette[0] == (0, 0, 0)
    assert palette[75] == (110, 0, 128)
    assert palette[150] == (240, 0, 0)
    assert palette[-1] == (255, 255, 255)


def test_rgb_image_geometry_channel_separation_and_fixed_levels() -> None:
    image = rasterize(flat_tile(-200, 0), 5)
    assert (image.width, image.height, image.stride) == (3, 10, 9)
    assert image.rgb[:45] == bytes(45)
    assert image.rgb[45:] == b"\xff" * 45
    assert image.frequency_at_row(0) == 22050
    assert image.frequency_at_row(4) == 0
    quieter = rasterize(flat_tile(-200, -60), 5)
    assert quieter.rgb[45:48] == bytes(sox_palette()[125])


def test_log_axis_and_frequency_reduction_keep_narrow_tone_visible() -> None:
    settings = SpectralSettings(window_frames=256, hop_frames=64)
    levels = [-200.0] * settings.bins
    levels[31] = 0.0
    tile = SpectralTile(
        settings=settings,
        first_column=0,
        columns=1,
        channels=(struct.pack("<129f", *levels), struct.pack("<f", -200) * 129),
    )
    image = rasterize(tile, 32, frequency_scale="log")
    assert image.frequency_at_row(0) == 22050
    assert image.frequency_at_row(31) == 20
    assert b"\xff\xff\xff" in image.rgb[:96]
    assert image.rgb[96:] == bytes(96)
    assert rasterize(tile, 1).rgb == b"\xff\xff\xff\x00\x00\x00"


def test_raster_validation_and_cancellation() -> None:
    tile = flat_tile(-60, -90)
    for floor in (math.inf, -201, 0):
        with pytest.raises(ValueError):
            rasterize(tile, 20, floor_db=floor)
    with pytest.raises(ValueError):
        rasterize(flat_tile(math.nan, 0), 20)
    cancel = CancellationToken()
    cancel.cancel()
    with pytest.raises(JobCancelled):
        rasterize(tile, 20, cancel=cancel)
