"""Native pop bands must preserve the scalar detector's decisions and bounds."""

import math
import random

import pytest
from openaudiocopy_kernels import PopBands, RealFFT

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.editor import pops
from openaudiocopy.core.editor.effect_samples import SampleCache
from openaudiocopy.core.spectral.model import AudioSamples

from .effect_helpers import MemoryAudio, region


class ScalarBands:
    """The original scalar band calculation, independent of the native helper."""

    def __init__(self, source: AudioSamples, cancel: CancellationToken) -> None:
        self.samples = SampleCache(source, cancel)
        self.fft = RealFFT(pops.WINDOW)

    def at(self, first: int, channel: int) -> tuple[float, ...]:
        self.samples.cancel.check()
        window = tuple(
            self.samples.sample(first + index, channel) * pops.HANN[index] / 32768
            if 0 <= first + index < self.samples.source.frames
            else 0.0
            for index in range(pops.WINDOW)
        )
        spectrum = self.fft.forward(window)
        levels = [
            20 * math.log10(max(1e-13, 4 * abs(value) / pops.WINDOW))
            for value in spectrum[:128]
        ]
        return tuple(
            max(-84.0, sum(levels[first : first + 32]) / 32)
            for first in range(0, 128, 32)
        )


def audio() -> MemoryAudio:
    rng = random.Random(5471)
    frames = []
    for index in range(19000):
        amplitude = 1000 if index < 4000 else 6000
        left = round(amplitude * math.sin(index * 0.07)) + rng.randrange(-80, 80)
        right = round(amplitude * math.cos(index * 0.19)) + rng.randrange(-80, 80)
        if index in (0, 251, 4800, 16127, 16385, 18999):
            left = 32767
        if index in (130, 5000, 16382, 18990):
            right = -32768
        frames.append((left, right))
    return MemoryAudio(frames)


def test_native_bands_match_scalar_at_channels_cache_edges_and_file_edges() -> None:
    source = audio()
    native = pops._Bands(source, CancellationToken())
    scalar = ScalarBands(source, CancellationToken())
    positions = (-256, -255, -7, 0, 1, 900, 16126, 16382, 16384, 18750, 18999, 19000)
    for first in positions + positions[::-1]:
        for channel in (0, 1):
            assert native.at(first, channel) == pytest.approx(
                scalar.at(first, channel), abs=1e-10
            )
    assert max(count for _first, count in source.reads) <= 16384


@pytest.mark.parametrize("channels", [1, 2, 3])
@pytest.mark.parametrize("sensitivity", [0.0, 6.0, 24.0])
@pytest.mark.parametrize("maximum_frames", [8, 512, 1024])
def test_native_detection_preserves_exact_scalar_candidates(
    channels: int,
    sensitivity: float,
    maximum_frames: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = audio()
    selection = region(37, source.frames - 11)
    options = {
        "channels": channels,
        "sensitivity_db": sensitivity,
        "maximum_frames": maximum_frames,
    }
    native = pops.find_pops(source, selection, CancellationToken(), **options)
    monkeypatch.setattr(pops, "_Bands", ScalarBands)
    scalar = pops.find_pops(source, selection, CancellationToken(), **options)
    assert native == scalar


def test_pop_pcm_cache_rejects_short_input_and_honors_cancellation() -> None:
    class ShortAudio:
        frames = 1000

        def read(self, start: int, count: int, cancel: CancellationToken) -> bytes:
            return bytes(count * 4 - 1)

    with pytest.raises(ValueError, match="incomplete stereo PCM block"):
        pops.find_pops(ShortAudio(), region(0, 1000), CancellationToken())

    class CancellingAudio:
        frames = 1000

        def read(self, start: int, count: int, cancel: CancellationToken) -> bytes:
            cancel.cancel()
            return bytes(count * 4)

    with pytest.raises(JobCancelled):
        pops.find_pops(CancellingAudio(), region(0, 1000), CancellationToken())


@pytest.mark.parametrize(
    ("pcm", "first", "channel"),
    [(bytes(1023), 0, 0), (bytes(1024), 1, 0), (bytes(1024), 0, 2), (b"", 0, 0)],
)
def test_native_pop_range_validation(pcm: bytes, first: int, channel: int) -> None:
    with pytest.raises(ValueError, match="Invalid PCM range"):
        PopBands(pops.HANN).levels(pcm, first, channel)


def test_native_pop_window_validation() -> None:
    with pytest.raises(ValueError, match="256-frame window"):
        PopBands((1.0,) * 128)
    with pytest.raises(ValueError, match="finite"):
        PopBands((math.nan,) * 256)
