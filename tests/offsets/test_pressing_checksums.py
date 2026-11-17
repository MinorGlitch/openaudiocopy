"""Shifted checksum expectations are direct scalar sums over authored PCM."""

import random
import struct

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.verification.accuraterip.pressings import PressingChecksums
from openaudiocopy.core.verification.accuraterip.records import TrackRecord


def window(start: int, end: int) -> SampleRange:
    return SampleRange(SampleFramePosition(start), SampleFramePosition(end))


@pytest.mark.parametrize("size", [1, 7, 1024, 65536])
@pytest.mark.parametrize("length", [9, 100, 12000])
def test_every_offset_matches_direct_sum_across_blocks(size: int, length: int) -> None:
    rng = random.Random(137)
    radius = 23
    values = [rng.randrange(2**32) for _ in range(length + 2 * radius)]
    pcm = struct.pack(f"<{len(values)}I", *values)
    start = 10000
    track_start = start - 2939
    checksums = PressingChecksums(
        track_start, window(start, start + length), radius=radius
    )
    for first in range(0, len(values), size):
        checksums.update(start - radius + first, pcm[first * 4 : (first + size) * 4])
    for offset in range(-radius, radius + 1):
        expected = (
            sum(
                (start - track_start + index + 1) * value
                for index, value in enumerate(
                    values[radius + offset : radius + offset + length]
                )
            )
            & 0xFFFFFFFF
        )
        assert checksums.checksum(offset) == expected


@pytest.mark.parametrize("missing", [0, 4, 12, 25, 29])
def test_padding_invalidates_only_windows_that_include_it(missing: int) -> None:
    checksums = PressingChecksums(10, window(10, 30), radius=5)
    values = list(range(30))
    for index, value in enumerate(values):
        checksums.update(5 + index, struct.pack("<I", value), observed=index != missing)
    for offset in range(-5, 6):
        if 5 + offset <= missing < 25 + offset:
            assert checksums.checksum(offset) is None
        else:
            assert checksums.checksum(offset) == sum(
                (i + 1) * value
                for i, value in enumerate(values[5 + offset : 25 + offset])
            )


def test_missing_input_is_not_zero_audio_and_matches_keep_all_offsets() -> None:
    checksums = PressingChecksums(100, window(100, 200), radius=5)
    checksums.update(98, struct.pack("<102I", *([1] * 102)))
    result = checksums.match(
        (TrackRecord(0, 5050, 0), TrackRecord(9, 5050, 0), TrackRecord(3, 5050, 0)),
        CancellationToken(),
    )
    assert result.checked_offsets == 2
    assert not result.complete
    assert [(m.offset_frames, m.confidence) for m in result.matches] == [
        (-2, 9),
        (-1, 9),
    ]


def test_silence_never_establishes_a_pressing_offset() -> None:
    checksums = PressingChecksums(20, window(20, 120), radius=5)
    checksums.update(15, bytes(110 * 4))
    result = checksums.match((TrackRecord(9, 0, 0),), CancellationToken())
    assert result.complete
    assert result.matches == ()


def test_cancellation_interrupts_search() -> None:
    checksums = PressingChecksums(0, window(2939, 6000))
    checksums.update(0, bytes(8939 * 4))
    cancel = CancellationToken()
    cancel.cancel()
    with pytest.raises(JobCancelled):
        checksums.match((TrackRecord(9, 1, 0),), cancel)
