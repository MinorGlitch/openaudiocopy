"""Mixed emphasis shares a decoder and keeps sample-exact seek behaviour."""

import struct
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot
from support.codecs import decode, encode, pcm
from support.playback import ClockSink

from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.models.emphasis import Emphasis, EmphasisRegion
from openaudiocopy.core.models.encoding import AudioTags, OpusSettings, OutputPreset
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.pcm.emphasis import DeemphasisFilter
from openaudiocopy.core.pcm.emphasis_tags import regions_from_tags, with_emphasis
from openaudiocopy.core.playback.emphasis import stream_audible
from openaudiocopy.core.playback.model import PlaybackState, Playlist
from openaudiocopy.playback.service import PlaybackService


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


@pytest.mark.parametrize("start", [0, 510])
@pytest.mark.parametrize("block_frames", [1, 79, 4096])
def test_adjacent_flagged_intervals_share_playback_history(
    start: int, block_frames: int
) -> None:
    audio = struct.pack("<hh", 18000, -18000) * 1000
    regions = regions_from_tags(
        AudioTags(
            (
                (
                    "OAC_EMPHASIS_RANGES",
                    '[[0,500,"present"],[500,1000,"present"]]',
                ),
            ),
        ),
        frames=1000,
    )

    class Source:
        def stream(
            self,
            ranges: tuple[SampleRange, ...],
            cancel: CancellationToken,
            consume: Callable[[bytes], None],
        ) -> None:
            for requested in ranges:
                for position in range(requested.start, requested.end, block_frames):
                    end = min(position + block_frames, requested.end)
                    consume(audio[position * 4 : end * 4])

    actual = bytearray()
    stream_audible(
        Source(),
        (SampleRange(SampleFramePosition(start), SampleFramePosition(1000)),),
        regions,
        CancellationToken(),
        actual.extend,
    )

    # Splitting a continuous indication in metadata must not add an audible
    # transient, whether playing across the split or seeking just after it.
    expected = DeemphasisFilter().process(audio)[start * 4 :]
    assert actual == expected


def _range(start: int, end: int) -> SampleRange:
    return SampleRange(SampleFramePosition(start), SampleFramePosition(end))


@pytest.mark.parametrize("block", [1, 113, 8192])
def test_disjoint_selections_include_only_requested_audio(block: int) -> None:
    audio = pcm(12000)
    regions = (
        EmphasisRegion(0, 1000, Emphasis.ABSENT),
        EmphasisRegion(1000, 3000, Emphasis.PRESENT),
        EmphasisRegion(3000, 4000, Emphasis.PRESENT),
        EmphasisRegion(4000, 7000, Emphasis.UNKNOWN),
        EmphasisRegion(7000, 11000, Emphasis.PRESENT),
        EmphasisRegion(11000, 12000, Emphasis.CORRECTED),
    )
    ranges = (_range(2857, 4201), _range(7300, 7900), _range(5000, 5300))
    whole = (
        audio[:4000]
        + DeemphasisFilter().process(audio[4000:16000])
        + audio[16000:28000]
        + DeemphasisFilter().process(audio[28000:44000])
        + audio[44000:]
    )
    calls = []

    class Source:
        def stream(
            self,
            ranges: tuple[SampleRange, ...],
            cancel: CancellationToken,
            consume: Callable[[bytes], None],
        ) -> None:
            calls.append(ranges)
            for selected in ranges:
                for start in range(selected.start, selected.end, block):
                    cancel.check()
                    consume(audio[start * 4 : min(start + block, selected.end) * 4])

    actual = bytearray()
    stream_audible(Source(), ranges, regions, CancellationToken(), actual.extend)
    assert actual == b"".join(whole[r.start * 4 : r.end * 4] for r in ranges)
    assert calls == [
        (_range(2601, 4201),),
        (_range(7044, 7900),),
        (_range(5000, 5300),),
    ]


def test_cancel_during_continuous_playback_stops_before_next_block() -> None:
    cancel = CancellationToken()
    delivered = []
    ranges = (_range(0, 5000),)

    class Source:
        def stream(
            self,
            ranges: tuple[SampleRange, ...],
            cancel: CancellationToken,
            consume: Callable[[bytes], None],
        ) -> None:
            for _ in range(5):
                consume(bytes(4000))

    def consume(block: bytes) -> None:
        delivered.append(block)
        cancel.cancel()

    with pytest.raises(JobCancelled):
        stream_audible(
            Source(),
            ranges,
            (EmphasisRegion(0, 5000, Emphasis.PRESENT),),
            cancel,
            consume,
        )
    assert len(delivered) == 1


def test_negative_disc_address_and_unspecified_regions_keep_their_coordinates() -> None:
    origin = -1000
    audio = pcm(4000)
    regions = (
        EmphasisRegion(-1000, -500, Emphasis.PRESENT),
        EmphasisRegion(-500, 0, Emphasis.ABSENT),
        EmphasisRegion(1000, 2000, Emphasis.PRESENT),
    )
    expected = bytearray(audio)
    for item in regions:
        if item.status == Emphasis.PRESENT:
            left, right = (item.start - origin) * 4, (item.end - origin) * 4
            expected[left:right] = DeemphasisFilter().process(audio[left:right])
    calls = []

    class Source:
        def stream(
            self,
            ranges: tuple[SampleRange, ...],
            cancel: CancellationToken,
            consume: Callable[[bytes], None],
        ) -> None:
            calls.append(ranges)
            for selected in ranges:
                for first in range(selected.start, selected.end, 29):
                    cancel.check()
                    end = min(first + 29, selected.end)
                    consume(audio[(first - origin) * 4 : (end - origin) * 4])

    actual = bytearray()
    selection = _range(-777, 2300)
    stream_audible(Source(), (selection,), regions, CancellationToken(), actual.extend)
    assert actual == expected[223 * 4 : 3300 * 4]
    assert calls == [(_range(-1000, 2300),)]


def test_mixed_opus_playback_has_no_additional_streams_or_underruns(
    tmp_path: Path,
    qtbot: QtBot,
) -> None:
    frames = 120 * 44100
    regions = tuple(
        EmphasisRegion(
            start,
            start + 4410,
            Emphasis.PRESENT if index % 2 else Emphasis.ABSENT,
        )
        for index, start in enumerate(range(0, frames, 4410))
    )
    path = tmp_path / "mixed.opus"
    encode(
        path,
        OutputPreset(identifier="opus", settings=OpusSettings()),
        pcm(44100) * 120,
        with_emphasis(AudioTags(), regions),
    )
    selection = _range(60 * 44100, 61 * 44100)
    raw = decode(path, selection.start, selection.end)
    corrected = b"".join(
        DeemphasisFilter().process(raw[start * 4 : (start + 4410) * 4])
        if index % 2
        else raw[start * 4 : (start + 4410) * 4]
        for index, start in enumerate(range(0, 44100, 4410))
    )

    class Source:
        def __init__(self, correct: bool) -> None:
            self.file = FileSource.inspect(path)
            self.correct = correct
            self.calls = 0

        def emphasis_regions(
            self, cancel: CancellationToken
        ) -> tuple[EmphasisRegion, ...]:
            return regions if self.correct else ()

        def stream(
            self,
            ranges: tuple[SampleRange, ...],
            cancel: CancellationToken,
            consume: Callable[[bytes], None],
        ) -> None:
            self.calls += 1
            self.file.stream(ranges, cancel, consume)

    observations = []
    for correct, expected in ((False, raw), (True, corrected)):
        source = Source(correct)
        sink = ClockSink(time.monotonic)
        service = PlaybackService(output_factory=lambda sink=sink: sink)
        errors = []
        service.error.connect(errors.append)
        started = time.monotonic()
        try:
            service.play(source, Playlist((selection,), ("Audition",)))
            qtbot.waitUntil(lambda service=service: not service.busy, timeout=10000)
            elapsed = time.monotonic() - started
            assert service.state == PlaybackState.STOPPED, errors
            assert not errors
            assert source.calls == 1
            assert bytes(sink.accepted) == expected
            assert sink.consumed == 44100
            # The clock counts the final drain as one starvation. No midstream
            # starvation is allowed while crossing the ten emphasis intervals.
            assert sink.starvations <= 1
            observations.append((correct, elapsed, sink.starvations))
        finally:
            service.stop()
            qtbot.waitUntil(lambda service=service: not service.busy)
            qtbot.waitUntil(service.shutdown)
    print("Opus playback timings and final-drain counts:", observations)
