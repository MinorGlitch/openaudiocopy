import math
import struct

import pytest

from openaudiocopy.core.spectral import SpectralSettings, SpectralTile, rasterize
from openaudiocopy.core.spectral.frequency import (
    frequency_at_fraction,
    frequency_fraction,
)


@pytest.mark.parametrize("hz", (0, 100, 700, 1000, 5000, 10000, 22050))
def test_mel_coordinates_follow_htk_formula(hz: int) -> None:
    maximum = 2595 * math.log10(1 + 22050 / 700)
    fraction = 2595 * math.log10(1 + hz / 700) / maximum
    assert frequency_fraction(hz, "mel") == pytest.approx(fraction)
    assert frequency_at_fraction(fraction, "mel") == pytest.approx(hz)


def test_mel_pixels_include_dc_and_keep_tones_at_the_labelled_frequency() -> None:
    settings = SpectralSettings(window_frames=2048, hop_frames=512)
    levels = [-200.0] * settings.bins
    levels[0] = 0.0
    levels[47] = 0.0
    tile = SpectralTile(
        settings=settings,
        first_column=0,
        columns=1,
        channels=(
            struct.pack(f"<{settings.bins}f", *levels),
            struct.pack("<f", -200.0) * settings.bins,
        ),
    )
    height = 220
    image = rasterize(tile, height, frequency_scale="mel")
    assert image.frequency_at_row(0) == pytest.approx(22050)
    assert image.frequency_at_row(height - 1) == 0
    assert image.minimum_hz == 0
    assert image.rgb[(height - 1) * 3 : height * 3] == b"\xff" * 3
    assert image.rgb[height * 3 :] == bytes(height * 3)

    hz = 47 * 44100 / 2048
    fraction = math.log10(1 + hz / 700) / math.log10(1 + 22050 / 700)
    row = round((1 - fraction) * (height - 1))
    assert image.rgb[row * 3 : row * 3 + 3] == b"\xff" * 3
    assert abs(image.frequency_at_row(row) - hz) < 44100 / 2048
