"""Exact stereo-zero statistics, addresses and missing coverage stay unchanged."""

import random
import struct
from dataclasses import asdict
from typing import cast

import pytest
from openaudiocopy_kernels import pcm_silence
from support.oracles.silence_meter import SilenceMeter as ReferenceMeter

from openaudiocopy.core.extraction.samples import PcmBlock
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.pcm.silence import SilenceMeter


def test_every_signed_word_and_stereo_channel() -> None:
    for value in range(-32768, 32768):
        for left, right in ((value, 0), (0, value)):
            block = struct.pack("<hhhhhh", 0, 0, left, right, 0, 0)
            expected = (2, abs(value), 1, 1) if value else (3, 0, 3, 3)
            assert pcm_silence(block) == expected


@pytest.mark.parametrize("chunk", [1, 127, 588, 4096, 10000])
def test_streaming_measurement_with_unobserved_gaps(chunk: int) -> None:
    pcm = random.Random(213).randbytes(10000 * 4)
    regions = [
        (pcm[: 123 * 4], True),
        (bytes(300 * 4), False),
        (bytes(700 * 4), True),
        (pcm, True),
    ]
    extent = SampleRange(
        SampleFramePosition(-1234),
        SampleFramePosition(-1234 + sum(len(data) // 4 for data, _ in regions)),
    )
    actual, expected = SilenceMeter(extent), ReferenceMeter(extent)
    start = extent.start
    for data, observed in regions:
        for offset in range(0, len(data), chunk * 4):
            block = PcmBlock(start, data[offset : offset + chunk * 4], observed)
            actual.update(block)
            expected.update(block)
            start = SampleFramePosition(start + block.frames)
    assert asdict(actual.measurement()) == asdict(expected.measurement())


def test_empty_and_invalid_native_input() -> None:
    assert pcm_silence(b"") == (0, 0, 0, 0)
    with pytest.raises(ValueError):
        pcm_silence(bytes(3))
    with pytest.raises(TypeError):
        pcm_silence(cast(bytes, bytearray(4)))
