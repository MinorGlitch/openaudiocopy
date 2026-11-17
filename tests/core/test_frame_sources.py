"""Compare frame selection with the original per-frame implementation."""

import random
from array import array
from dataclasses import replace

import pytest
import secure_frame_reference as reference
from core.test_isolated_word_positions import scalar_positions

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.extraction.secure import frame_sources
from openaudiocopy.core.extraction.secure.fragments import WordRead
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange


@pytest.mark.parametrize("seed", range(12))
@pytest.mark.parametrize("limit", [0, 1, 3, 4096])
def test_frame_sources_preserve_values_votes_unknowns_and_span_limits(
    seed: int, limit: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    rng = random.Random(seed)
    frames = 240
    pcm = rng.randbytes(frames * 4)
    reads = tuple(WordRead(i + 1, 50, i, pcm, bytes(frames * 2)) for i in range(16))
    origins = [array("i", range(frames * 2)) for _ in reads]
    for read_index, read in enumerate(reads):
        flags = bytearray(read.flags)
        data = bytearray(read.pcm)
        for _ in range(60):
            frame = rng.randrange(frames)
            kind = rng.randrange(4)
            if kind == 0:
                flags[frame * 2] = 1
            elif kind == 1:
                data[frame * 4] ^= 4
            elif kind == 2:
                origins[read_index][frame * 2] = -2
            else:
                origins[read_index][frame * 2] = -3
        reads = (
            *reads[:read_index],
            replace(read, pcm=bytes(data), flags=bytes(flags)),
            *reads[read_index + 1 :],
        )
    monkeypatch.setattr(frame_sources, "MAX_SOURCE_SPANS", limit)
    monkeypatch.setattr(reference, "MAX_SOURCE_SPANS", limit)
    args = (
        frames * 2,
        origins,
        reads,
        0,
        SampleRange(SampleFramePosition(500), SampleFramePosition(500 + frames)),
        6,
        CancellationToken(),
    )
    actual, sources = frame_sources.select_frames(*args, unplaced_reads=seed % 4)
    expected, expected_sources = reference.select_frames(
        args[0],
        scalar_positions(args[0], origins),
        *args[2:],
        unplaced_reads=seed % 4,
    )
    # The scalar reference predates read-conflict reporting. Keep comparing all
    # selection results; dedicated conflict tests cover the new diagnostic.
    assert replace(actual, portions=(), conflicting_ranges=()) == expected
    assert sources == expected_sources
    for portion in actual.confirmed:
        assert (
            portion.pcm == pcm[portion.start * 4 : (portion.start + portion.frames) * 4]
        )


def test_cancellation_still_interrupts_long_source_runs() -> None:
    cancel = CancellationToken()
    cancel.cancel()
    with pytest.raises(JobCancelled):
        frame_sources.select_frames(
            2000,
            [],
            (),
            0,
            SampleRange(SampleFramePosition(0), SampleFramePosition(1000)),
            6,
            cancel,
        )


@pytest.mark.parametrize(
    "disruption", [None, "warning", "unknown", "different", "jump"]
)
@pytest.mark.parametrize("unplaced", [0, 15, 16])
@pytest.mark.parametrize("limit", [0, 1, 2, 4096])
def test_unanimous_batches_match_frame_selection(
    disruption: str | None,
    unplaced: int,
    limit: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(frame_sources, "MAX_SOURCE_SPANS", limit)
    monkeypatch.setattr(reference, "MAX_SOURCE_SPANS", limit)
    frames = 640
    pcm = random.Random(128).randbytes(frames * 4)
    reads = [WordRead(i, 3, i * 2, pcm, bytes(frames * 2)) for i in range(16)]
    origins = [array("i", range(frames * 2)) for _ in reads]
    if disruption == "warning":
        flags = bytearray(reads[0].flags)
        flags[512] = 1
        reads[0] = replace(reads[0], flags=bytes(flags))
    elif disruption == "unknown":
        origins[0][512] = -2
    elif disruption == "different":
        changed = bytearray(pcm)
        changed[1024] ^= 1
        reads[0] = replace(reads[0], pcm=bytes(changed))
    elif disruption == "jump":
        origins[0][512:514] = array("i", [516, 517])
    args = (
        frames * 2,
        origins,
        tuple(reads),
        0,
        SampleRange(SampleFramePosition(500), SampleFramePosition(500 + frames)),
        6,
        CancellationToken(),
    )
    actual, sources = frame_sources.select_frames(*args, unplaced_reads=unplaced)
    expected, expected_sources = reference.select_frames(
        args[0],
        scalar_positions(args[0], origins),
        *args[2:],
        unplaced_reads=unplaced,
    )
    assert replace(actual, portions=(), conflicting_ranges=()) == expected
    assert sources == expected_sources
    for portion in actual.confirmed:
        assert (
            portion.pcm == pcm[portion.start * 4 : (portion.start + portion.frames) * 4]
        )


@pytest.mark.parametrize("missing_prefix", [1, 572])
def test_audio_before_the_first_placed_word_remains_unresolved(
    missing_prefix: int,
) -> None:
    # A late starting alignment can place a suffix while the requested prefix
    # has no original positions. Negative indices must not wrap into that suffix.
    frames = 16
    pcm = random.Random(7208).randbytes(frames * 4)
    absolute = 588 + missing_prefix
    reads = tuple(
        WordRead(
            acquisition_id=index + 1,
            read_start=absolute // 588,
            word_offset=absolute % 588 * 2,
            pcm=pcm,
            flags=bytes(frames * 2),
        )
        for index in range(6)
    )
    origins = [array("i", range(frames * 2)) for _ in reads]
    wanted = SampleRange(
        SampleFramePosition(588), SampleFramePosition(absolute + frames)
    )
    result, sources = frame_sources.select_frames(
        word_count=frames * 2,
        origins=origins,
        reads=reads,
        first=-missing_prefix * 2,
        wanted=wanted,
        required=6,
        cancel=CancellationToken(),
    )

    assert result.pcm is None
    assert result.unresolved == (
        SampleRange(SampleFramePosition(0), SampleFramePosition(missing_prefix)),
    )
    assert len(result.confirmed) == 1
    assert result.confirmed[0].start == missing_prefix
    assert result.confirmed[0].pcm == pcm
    assert all(span.source.start >= absolute for span in sources)
