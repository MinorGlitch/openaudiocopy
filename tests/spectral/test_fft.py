"""Compare the vendored FFT with a separate direct DFT and known transforms."""

import cmath
import math
import random
from concurrent.futures import ThreadPoolExecutor

import pytest
from openaudiocopy_kernels import RealFFT


def dft(values: tuple[float, ...]) -> tuple[complex, ...]:
    size = len(values)
    return tuple(
        sum(
            value * cmath.exp(-2j * math.pi * bin_index * position / size)
            for position, value in enumerate(values)
        )
        for bin_index in range(size // 2 + 1)
    )


@pytest.mark.parametrize("size", [8, 32, 256])
def test_forward_matches_independent_direct_dft(size: int) -> None:
    randomizer = random.Random(size)
    values = tuple(randomizer.uniform(-1, 1) for _ in range(size))
    fft = RealFFT(size)
    actual = fft.forward(values)
    assert actual == pytest.approx(dft(values), abs=1e-11)
    assert fft.inverse(actual) == pytest.approx(values, abs=1e-14)


def test_impulse_dc_nyquist_and_signed_phase() -> None:
    fft = RealFFT(64)
    impulse = (1.0,) + (0.0,) * 63
    assert fft.forward(impulse) == (1 + 0j,) * 33
    assert fft.forward((0.5,) * 64) == (32 + 0j,) + (0j,) * 32
    alternating = tuple(0.5 * (-1) ** n for n in range(64))
    assert fft.forward(alternating) == (0j,) * 32 + (32 + 0j,)
    sine = tuple(math.sin(2 * math.pi * 7 * n / 64) for n in range(64))
    assert fft.forward(sine)[7] == pytest.approx(-32j, abs=1e-13)


def test_shared_plan_concurrent_calls_preserve_samples() -> None:
    fft = RealFFT(256)
    inputs = [
        tuple(math.sin(n * phase / 123) for n in range(256)) for phase in range(8)
    ]
    with ThreadPoolExecutor(max_workers=4) as pool:
        spectra = tuple(pool.map(fft.forward, inputs))
        outputs = tuple(pool.map(fft.inverse, spectra))
    for output, original in zip(outputs, inputs, strict=True):
        assert output == pytest.approx(original, abs=1e-14)


@pytest.mark.parametrize("size", [0, 1, 7, 9, 65537, 131072])
def test_invalid_fft_size(size: int) -> None:
    with pytest.raises(ValueError):
        RealFFT(size)


def test_rejects_wrong_size_nonfinite_and_nonreal_end_bins() -> None:
    fft = RealFFT(8)
    for values in ((0.0,) * 7, (math.nan,) * 8, (math.inf,) * 8):
        with pytest.raises(ValueError):
            fft.forward(values)
    for bins in ((0j,) * 4, (1j,) * 5, (complex(math.nan),) * 5):
        with pytest.raises(ValueError):
            fft.inverse(bins)
