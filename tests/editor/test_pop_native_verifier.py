"""Independent DFT and input-edge checks for native pop analysis."""

import math
import random
import struct

import pytest
from openaudiocopy_kernels import PopBands

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.editor import pops

from .effect_helpers import MemoryAudio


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
