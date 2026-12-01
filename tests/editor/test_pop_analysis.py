"""Native pop bands must preserve the scalar detector's decisions and bounds."""

import math
import random
import struct

import pytest
from openaudiocopy_kernels import PopBands, RealFFT
from support.editor import MemoryAudio, region

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.editor import pops
from openaudiocopy.core.editor.effect_samples import SampleCache
from openaudiocopy.core.spectral.model import AudioSamples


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


def _window() -> tuple[float, ...]:
    return tuple((1 - math.cos(2 * math.pi * index / 255)) / 2 for index in range(256))


def _direct_bands(samples: list[int]) -> tuple[float, ...]:
    values = [
        value * weight / 32768 for value, weight in zip(samples, _window(), strict=True)
    ]
    levels = []
    for frequency in range(128):
        real = math.fsum(
            value * math.cos(2 * math.pi * frequency * index / 256)
            for index, value in enumerate(values)
        )
        imaginary = math.fsum(
            -value * math.sin(2 * math.pi * frequency * index / 256)
            for index, value in enumerate(values)
        )
        amplitude = 4 * math.hypot(real, imaginary) / 256
        levels.append(20 * math.log10(max(1e-13, amplitude)))
    return tuple(
        max(-84.0, math.fsum(levels[first : first + 32]) / 32)
        for first in range(0, 128, 32)
    )


@pytest.mark.parametrize("channel", [0, 1])
def test_native_pop_bands_match_direct_dft_and_pcm_channel_order(channel: int) -> None:
    randomizer = random.Random(147)
    selected = [randomizer.randint(-32768, 32767) for _ in range(256)]
    opposite = [32767 if index % 2 else -32768 for index in range(256)]
    pairs = list(zip(selected, opposite, strict=True))
    if channel:
        pairs = [(right, left) for left, right in pairs]
    # Unrelated prefix/suffix verify that frame offsets are not byte/sample offsets.
    pcm = b"\xff\x7f\x00\x80" * 23
    pcm += b"".join(struct.pack("<hh", *pair) for pair in pairs)
    pcm += b"\xff\x7f\x00\x80" * 19
    actual = PopBands(_window()).levels(pcm, 23, channel)
    assert actual == pytest.approx(_direct_bands(selected), abs=1e-10)


@pytest.mark.parametrize("first", [-255, -127, 0, 1])
def test_single_frame_document_zero_extension_matches_impulse_equation(
    first: int,
) -> None:
    source = MemoryAudio([(32767, -32768)])
    analysis = pops._Bands(source, CancellationToken())
    for channel, sample in ((0, 32767), (1, -32768)):
        coefficient = _window()[-first] if -256 < first <= 0 else 0.0
        amplitude = 4 * abs(sample * coefficient / 32768) / 256
        expected = max(-84.0, 20 * math.log10(max(1e-13, amplitude)))
        assert analysis.at(first, channel) == pytest.approx((expected,) * 4, abs=1e-10)
    assert all(first == 0 and count == 1 for first, count in source.reads)


def test_cancelled_cached_and_wholly_outside_probes_do_not_bypass_cancellation() -> (
    None
):
    source = MemoryAudio([(20, -30)] * 400)
    cancel = CancellationToken()
    analysis = pops._Bands(source, cancel)
    analysis.at(0, 0)
    before = len(source.reads)
    cancel.cancel()
    for first in (0, -256, 400):
        with pytest.raises(JobCancelled):
            analysis.at(first, 0)
    assert len(source.reads) == before


@pytest.mark.parametrize("omitted", [1, 2, 3, 4])
def test_edge_cache_never_hides_a_short_source_read(omitted: int) -> None:
    class ShortAudio:
        frames = 1

        def read(self, start: int, count: int, cancel: CancellationToken) -> bytes:
            assert start == 0 and count == 1
            return bytes(4 - omitted)

    analysis = pops._Bands(ShortAudio(), CancellationToken())
    with pytest.raises(ValueError, match="incomplete stereo PCM block"):
        analysis.at(-127, 0)
