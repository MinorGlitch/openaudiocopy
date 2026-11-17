"""A provenance bound must not discard frames whose sources are already retained."""

import random
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.secure import frame_sources
from openaudiocopy.core.extraction.secure.fragments import WordRead
from openaudiocopy.core.extraction.secure.positions import word_positions
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange


def _observations(
    frames: int, alternating_frames: int
) -> tuple[bytes, tuple[WordRead, ...]]:
    pcm = random.Random(9174).randbytes((frames + 2) * 4)
    reads = []
    for index in range(16):
        flags = bytearray((frames + 2) * 2)
        if index == 15:
            for frame in range(1, alternating_frames, 2):
                flags[(frame + 2) * 2 : (frame + 3) * 2] = b"\1\1"
        reads.append(WordRead(index + 1, 0, 0, pcm, bytes(flags)))
    return pcm, tuple(reads)


@pytest.mark.parametrize("unanimous_tail", [False, True])
def test_source_limit_preserves_all_recorded_prefix_frames_and_sources(
    unanimous_tail: bool,
) -> None:
    limit = frame_sources.MAX_SOURCE_SPANS
    frames = limit + (128 if unanimous_tail else 2)
    alternating = limit if unanimous_tail else frames
    pcm, reads = _observations(frames, alternating)
    wanted = SampleRange(SampleFramePosition(2), SampleFramePosition(frames + 2))

    agreement, sources = frame_sources.select_frames(
        (frames + 2) * 2,
        [word_positions(0, (frames + 2) * 2) for _ in reads],
        reads,
        4,
        wanted,
        6,
        CancellationToken(),
    )

    assert len(agreement.confirmed) == 1
    assert agreement.confirmed[0].pcm == pcm[8 : (limit + 2) * 4]
    assert agreement.unresolved == (
        SampleRange(SampleFramePosition(limit), SampleFramePosition(frames)),
    )
    assert len(sources) == limit
    assert (
        sum(part.frames for part in agreement.confirmed)
        + sum(part.frames for part in agreement.unresolved)
        == frames
    )
    for frame, span in enumerate(sources):
        assert span.source == SampleRange(
            SampleFramePosition(frame + 2), SampleFramePosition(frame + 3)
        )
        assert len(span.observations) == (15 if frame % 2 else 16)
        for source in span.observations:
            read = reads[source.acquisition_id - 1]
            word = source.word_offset
            assert word == (frame + 2) * 2
            assert not any(read.flags[word : word + 2])
            assert (
                read.pcm[word * 2 : word * 2 + 4]
                == pcm[(frame + 2) * 4 : (frame + 3) * 4]
            )


def test_source_limit_retains_earlier_gaps_and_conflicting_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(frame_sources, "MAX_SOURCE_SPANS", 8)
    frames = 12
    pcm, reads = _observations(frames, frames)
    changed = []
    for index, read in enumerate(reads):
        flags = bytearray(read.flags)
        flags[10:12] = b"\1\1"  # Relative frame 3 has no eligible original.
        audio = bytearray(read.pcm)
        if index == 14:
            audio[28] ^= 4  # A clean minority disagrees at relative frame 5.
        changed.append(replace(read, pcm=bytes(audio), flags=bytes(flags)))
    reads = tuple(changed)

    agreement, sources = frame_sources.select_frames(
        (frames + 2) * 2,
        [word_positions(0, (frames + 2) * 2) for _ in reads],
        reads,
        4,
        SampleRange(SampleFramePosition(2), SampleFramePosition(frames + 2)),
        6,
        CancellationToken(),
    )

    assert agreement.unresolved == (
        SampleRange(SampleFramePosition(3), SampleFramePosition(4)),
        SampleRange(SampleFramePosition(9), SampleFramePosition(12)),
    )
    assert agreement.conflicting_ranges == (
        SampleRange(SampleFramePosition(5), SampleFramePosition(6)),
    )
    assert len(sources) == 8
    selected = {
        part.start + frame: part.pcm[frame * 4 : (frame + 1) * 4]
        for part in agreement.confirmed
        for frame in range(part.frames)
    }
    assert set(selected) == {0, 1, 2, 4, 5, 6, 7, 8}
    assert all(
        value == pcm[(frame + 2) * 4 : (frame + 3) * 4]
        for frame, value in selected.items()
    )
