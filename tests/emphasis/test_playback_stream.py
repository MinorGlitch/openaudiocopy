"""Mixed emphasis shares a decoder and keeps sample-exact seek behaviour."""

from collections.abc import Callable
from pathlib import Path

import pytest
from audio_codecs.helpers import decode, encode, pcm

from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.models.emphasis import Emphasis, EmphasisRegion
from openaudiocopy.core.models.encoding import AudioTags, OpusSettings, OutputPreset
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.pcm.emphasis import DeemphasisFilter
from openaudiocopy.core.pcm.emphasis_tags import with_emphasis
from openaudiocopy.core.playback.emphasis import stream_audible


def region(start: int, end: int) -> SampleRange:
    return SampleRange(SampleFramePosition(start), SampleFramePosition(end))


def alternating(frames: int, size: int) -> tuple[EmphasisRegion, ...]:
    return tuple(
        EmphasisRegion(
            start,
            min(start + size, frames),
            Emphasis.PRESENT if index % 2 else Emphasis.ABSENT,
        )
        for index, start in enumerate(range(0, frames, size))
    )


def corrected(audio: bytes, regions: tuple[EmphasisRegion, ...]) -> bytes:
    return b"".join(
        DeemphasisFilter().process(audio[r.start * 4 : r.end * 4])
        if r.status == Emphasis.PRESENT
        else audio[r.start * 4 : r.end * 4]
        for r in regions
    )


@pytest.mark.parametrize("block", [1, 79, 4096])
@pytest.mark.parametrize("start", [0, 501, 801])
def test_mixed_selection_uses_one_stream_and_matches_full_playback(
    block: int, start: int
) -> None:
    audio = pcm(6000)
    regions = alternating(6000, 500)
    calls = []

    class Source:
        def stream(
            self,
            ranges: tuple[SampleRange, ...],
            cancel: CancellationToken,
            consume: Callable[[bytes], None],
        ) -> None:
            calls.append(ranges)
            for requested in ranges:
                for first in range(requested.start, requested.end, block):
                    cancel.check()
                    end = min(first + block, requested.end)
                    consume(audio[first * 4 : end * 4])

    actual = bytearray()
    stream_audible(
        Source(), (region(start, 5800),), regions, CancellationToken(), actual.extend
    )
    assert actual == corrected(audio, regions)[start * 4 : 5800 * 4]
    assert len(calls) == 1
    first = max(500, start - 256) if start else 0
    assert calls == [(region(first, 5800),)]


@pytest.mark.parametrize("fault", ["short", "long", "partial", "cancel"])
def test_continuous_filter_checks_extent_and_cancellation(fault: str) -> None:
    token = CancellationToken()

    class Source:
        def stream(
            self,
            ranges: tuple[SampleRange, ...],
            cancel: CancellationToken,
            consume: Callable[[bytes], None],
        ) -> None:
            if fault == "cancel":
                cancel.cancel()
            size = {"short": 396, "long": 404, "partial": 399, "cancel": 400}[fault]
            consume(bytes(size))

    with pytest.raises(JobCancelled if fault == "cancel" else ValueError):
        stream_audible(
            Source(),
            (region(0, 100),),
            alternating(100, 25),
            token,
            lambda _: None,
        )


def test_opus_audition_does_not_restart_decode_at_emphasis_boundaries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "mixed.opus"
    audio = pcm(44100) * 120
    regions = alternating(len(audio) // 4, 4410)
    encode(
        path,
        OutputPreset(identifier="opus", settings=OpusSettings()),
        audio,
        with_emphasis(AudioTags(), regions),
    )
    start, end = 60 * 44100, 61 * 44100
    decoded = decode(path, start, end)
    expected = corrected(decoded, alternating(44100, 4410))
    calls = []
    original = FileSource.stream

    def stream(
        self: FileSource,
        ranges: tuple[SampleRange, ...],
        cancel: CancellationToken,
        consume: Callable[[bytes], None],
    ) -> None:
        calls.append(ranges)
        original(self, ranges, cancel, consume)

    monkeypatch.setattr(FileSource, "stream", stream)
    actual = bytearray()
    stream_audible(
        FileSource.inspect(path),
        (region(start, end),),
        regions,
        CancellationToken(),
        actual.extend,
    )
    assert actual == expected
    assert calls == [(region(start, end),)]
