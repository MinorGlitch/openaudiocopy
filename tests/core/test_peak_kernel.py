"""Exact signed-16 peaks, independent of channel, block size and native byte order."""

import random
import struct

import pytest
from openaudiocopy_kernels import pcm_peak

from openaudiocopy.core.pcm.peak import PeakMeter


def test_every_signed_word_in_each_stereo_channel() -> None:
    for word in range(-32768, 32768):
        assert pcm_peak(struct.pack("<hh", word, 0)) == abs(word)
        assert pcm_peak(struct.pack("<hh", 0, word)) == abs(word)


@pytest.mark.parametrize("frames", [1, 17, 588, 4096])
@pytest.mark.parametrize("last", [-32768, 32767, -12345])
def test_streaming_peak_and_short_tail(frames: int, last: int) -> None:
    rng = random.Random(421)
    words = [rng.randrange(-1000, 1001) for _ in range(5001 * 2)]
    words[-1] = last
    pcm = struct.pack(f"<{len(words)}h", *words)
    meter = PeakMeter()
    for offset in range(0, len(pcm), frames * 4):
        block = pcm[offset : offset + frames * 4]
        expected = max(abs(w[0]) for w in struct.iter_unpack("<h", block))
        assert pcm_peak(block) == expected
        meter.update(block)
    assert meter.peak == max(map(abs, words))
    meter.update(b"")
    assert meter.peak == abs(last)


def test_empty_silent_and_invalid_blocks() -> None:
    assert pcm_peak(b"") == pcm_peak(bytes(4096)) == 0
    meter = PeakMeter()
    meter.update(struct.pack("<hh", 12, -123))
    for length in (1, 2, 3, 5):
        with pytest.raises(ValueError):
            meter.update(bytes(length))
        assert meter.peak == 123
    with pytest.raises(TypeError):
        pcm_peak(bytearray(4))  # type: ignore[arg-type]
