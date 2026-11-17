"""Independent SoX samples and analytic 50/15 us response; no runtime SoX."""

import hashlib
import math
import struct
from collections.abc import Callable
from pathlib import Path

import pytest
from openaudiocopy_kernels import pcm_deemphasis

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.models.emphasis import Emphasis, EmphasisRegion
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.pcm.emphasis import DeemphasisFilter, EmphasisProcessor
from openaudiocopy.core.playback.emphasis import stream_audible

FIXTURES = Path(__file__).parents[1] / "fixtures" / "emphasis"


@pytest.mark.parametrize("block", [1, 37, 588, 8192, 44100])
def test_matches_independent_sox_samples_across_buffers(block: int) -> None:
    audio = (FIXTURES / "source.pcm").read_bytes()
    expected = (FIXTURES / "sox-deemphasis.pcm").read_bytes()
    assert hashlib.sha256(expected).hexdigest() == (
        "943f9d6bb2d4745d8e10d12bad914eed9340fc303ba16e7ec43c5058c85dcd6b"
    )
    filter = DeemphasisFilter()
    actual = b"".join(
        filter.process(audio[i : i + block * 4])
        for i in range(0, len(audio), block * 4)
    )
    values = struct.unpack(f"<{len(actual) // 2}h", actual)
    reference = struct.unpack(f"<{len(expected) // 2}h", expected)
    assert max(abs(a - b) for a, b in zip(values, reference, strict=True)) <= 1
    assert actual == DeemphasisFilter().process(audio)


@pytest.mark.parametrize("frequency", [100, 1000, 3000, 10000, 20000])
def test_matches_analog_response(frequency: int) -> None:
    frames = 44100
    audio = b"".join(
        struct.pack(
            "<hh", round(18000 * math.sin(2 * math.pi * frequency * i / 44100)), 0
        )
        for i in range(frames)
    )
    samples = struct.unpack(f"<{frames * 2}h", DeemphasisFilter().process(audio))
    assert not any(samples[1::2])
    amplitude = math.sqrt(
        sum(n * n for n in samples[4096::2]) / len(samples[4096::2]) * 2
    )
    measured = 20 * math.log10(amplitude / 18000)
    s = 2j * math.pi * frequency
    expected = 20 * math.log10(abs((1 + 15e-6 * s) / (1 + 50e-6 * s)))
    assert abs(measured - expected) < 0.07


def test_dc_and_native_input_bounds() -> None:
    audio = struct.pack("<hh", 32767, -32768) * 1000
    assert DeemphasisFilter().process(audio)[-400:] == audio[-400:]
    with pytest.raises(ValueError):
        pcm_deemphasis(b"\0", (0.0,) * 8)
    with pytest.raises(ValueError):
        pcm_deemphasis(b"\0" * 4, (float("nan"),) * 8)


def test_mixed_audio_and_cancellation() -> None:
    audio = (FIXTURES / "source.pcm").read_bytes()
    regions = (
        EmphasisRegion(0, 10000, Emphasis.ABSENT),
        EmphasisRegion(10000, 30000, Emphasis.PRESENT),
        EmphasisRegion(30000, 44100, Emphasis.CORRECTED),
    )
    cancel = CancellationToken()
    processor = EmphasisProcessor(regions, 44100, cancel)
    actual = processor.process(audio[:12348]) + processor.process(audio[12348:])
    processor.finish()
    assert (
        actual
        == audio[:40000]
        + DeemphasisFilter().process(audio[40000:120000])
        + audio[120000:]
    )
    cancel.cancel()
    with pytest.raises(JobCancelled):
        processor.finish()


def test_seek_reconstructs_filter_history_without_reading_the_whole_track() -> None:
    audio = (FIXTURES / "source.pcm").read_bytes()
    requests = []

    class Source:
        def stream(
            self,
            ranges: tuple[SampleRange, ...],
            cancel: CancellationToken,
            consume: Callable[[bytes], None],
        ) -> None:
            for region in ranges:
                requests.append(region)
                for i in range(region.start, region.end, 79):
                    consume(audio[i * 4 : min(i + 79, region.end) * 4])

    actual = bytearray()
    stream_audible(
        Source(),
        (SampleRange(SampleFramePosition(20000), SampleFramePosition(21000)),),
        (EmphasisRegion(0, 44100, Emphasis.PRESENT),),
        CancellationToken(),
        actual.extend,
    )
    assert actual == DeemphasisFilter().process(audio)[80000:84000]
    assert sum(r.frames for r in requests) == 1256
