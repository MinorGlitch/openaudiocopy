"""Native PCM arithmetic against the original scalar code and integer boundaries."""

import random
import struct

import pytest
from openaudiocopy_kernels import pcm_fade, pcm_gain
from support.oracles import scalar_kernels as reference

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.models.normalization import NormalizationGain
from openaudiocopy.core.models.processing import FadeSettings, PcmProcessing
from openaudiocopy.core.models.units import SampleFrameCount
from openaudiocopy.core.pcm.processing import PcmProcessor, apply_gain


@pytest.mark.parametrize(
    ("numerator", "denominator"),
    [(0, 1), (1, 1), (1, 3), (32111, 5678), (32767, 32768), (2**32 - 1, 3)],
)
def test_gain_exhausts_signed_words_and_clipping(
    numerator: int, denominator: int
) -> None:
    pcm = struct.pack("<65536h", *range(-32768, 32768))
    gain = NormalizationGain(numerator=numerator, denominator=denominator)
    expected = reference.apply_gain(pcm, gain, CancellationToken())
    assert pcm_gain(pcm, numerator, denominator) == expected
    assert apply_gain(pcm, gain, CancellationToken()) == expected


@pytest.mark.parametrize("chunk", [1, 589, 4096, 20001])
@pytest.mark.parametrize("durations", [(0, 0), (8500, 0), (0, 12500), (15000, 19000)])
def test_fades_preserve_order_rounding_and_block_boundaries(
    chunk: int, durations: tuple[int, int]
) -> None:
    pcm = random.Random(671).randbytes(20001 * 4)
    settings = PcmProcessing(FadeSettings(*map(SampleFrameCount, durations)))
    actual = PcmProcessor(settings, SampleFrameCount(20001), CancellationToken())
    expected = reference.PcmProcessor(
        settings, SampleFrameCount(20001), CancellationToken()
    )
    for start in range(0, len(pcm), chunk * 4):
        block = pcm[start : start + chunk * 4]
        assert actual.process(block) == expected.process(block)
    actual.finish()
    expected.finish()


@pytest.mark.parametrize("first", [0, 2**48, 2**63, 2**64 - 5])
def test_fade_large_positions_do_not_overflow(first: int) -> None:
    frames = 2**64 - 1
    pcm = struct.pack("<8h", -32768, 32767, -1, 1, -12345, 6789, 0, -30000)
    expected = []
    for index, (left, right) in enumerate(struct.iter_unpack("<hh", pcm)):
        position = first + index
        for word in (left, right):
            if position > 0:
                word = reference._scale(word, frames - position, frames)
            word = reference._scale(word, position, frames)
            expected.append(word)
    assert pcm_fade(pcm, first, frames, frames, frames) == struct.pack("<8h", *expected)


def test_kernel_bounds_and_immutable_inputs() -> None:
    assert pcm_gain(b"", 2, 3) == pcm_fade(b"", 1, 1, 0, 0) == b""
    for pcm in (b"x", bytes(2), bytes(5)):
        with pytest.raises(ValueError):
            pcm_gain(pcm, 2, 1)
        with pytest.raises(ValueError):
            pcm_fade(pcm, 0, 10, 1, 1)
    with pytest.raises(ValueError):
        pcm_gain(bytes(4), 1, 0)
    for first, frames in [(0, 0), (2, 1), (1, 1)]:
        with pytest.raises(ValueError):
            pcm_fade(bytes(4), first, frames, 1, 1)
    with pytest.raises(TypeError):
        pcm_gain(bytearray(4), 2, 3)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        pcm_fade(bytearray(4), 0, 1, 1, 1)  # type: ignore[arg-type]


class CountingCancellation(CancellationToken):
    def __init__(self, limit: int) -> None:
        super().__init__()
        self.limit = limit
        self.checks = 0

    def check(self) -> None:
        self.checks += 1
        if self.checks == self.limit:
            self.cancel()
        super().check()


@pytest.mark.parametrize("limit", [1, 2, 3, 7])
def test_processing_keeps_original_cancellation_checkpoints(limit: int) -> None:
    pcm = bytes(20001 * 4)
    settings = PcmProcessing(FadeSettings(SampleFrameCount(20001)))
    for processor_type in (reference.PcmProcessor, PcmProcessor):
        token = CountingCancellation(limit)
        with pytest.raises(JobCancelled):
            processor_type(settings, SampleFrameCount(20001), token).process(pcm)
        assert token.checks == limit
    for operation in (reference.apply_gain, apply_gain):
        token = CountingCancellation(limit)
        with pytest.raises(JobCancelled):
            operation(pcm, NormalizationGain(numerator=2), token)
        assert token.checks == limit
