"""Exclude only originals that cannot supply a clean intact stereo frame."""

from array import array

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.secure.fragments import (
    DELETED,
    UNAVAILABLE,
    UNKNOWN,
    PairMapping,
    WordRead,
)
from openaudiocopy.core.extraction.secure.frame_sources import (
    _possible_clean_frame,
    select_frames,
)
from openaudiocopy.core.extraction.secure.word_order import order_words
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange


def test_partial_eligibility_matches_all_possible_clean_original_pairs() -> None:
    for words in range(1, 7):
        states = (DELETED, UNAVAILABLE, UNKNOWN, *range(words))
        for flag_bits in range(1 << words):
            flags = bytes(bool(flag_bits & (1 << word)) for word in range(words))
            read = WordRead(1, 0, 1, bytes(words * 2), flags)
            for left in states:
                for right in states:
                    expected = left == right == UNKNOWN or any(
                        left in (UNKNOWN, word)
                        and right in (UNKNOWN, word + 1)
                        and not any(flags[word : word + 2])
                        for word in range(words - 1)
                    )
                    assert _possible_clean_frame(read, left, right) == expected


@pytest.mark.parametrize(
    ("positions", "flags", "recoverable"),
    [
        ((0, UNKNOWN), b"\0\1", True),
        ((UNKNOWN, 1), b"\1\0", True),
        ((1, UNKNOWN), b"\0\0", True),
        ((UNKNOWN, 0), b"\0\0", True),
        ((0, UNKNOWN), b"\0\0", False),
        ((UNKNOWN, 1), b"\0\0", False),
        ((UNKNOWN, UNKNOWN), b"\0\0", False),
        ((UNKNOWN, UNKNOWN), b"\1\1", False),
        ((UNKNOWN, DELETED), b"\0\0", True),
        ((DELETED, UNKNOWN), b"\0\0", True),
        ((UNKNOWN, UNAVAILABLE), b"\0\0", True),
        ((UNAVAILABLE, UNKNOWN), b"\0\0", True),
    ],
)
@pytest.mark.parametrize("support", [2, 3, 5, 6])
def test_partial_exclusion_preserves_unknown_votes_and_local_clean_floor(
    positions: tuple[int, int], flags: bytes, recoverable: bool, support: int
) -> None:
    pcm = b"\x11\x12\x21\x22"
    reads = tuple(
        WordRead(index + 1, 0, 1, pcm, bytes(2) if index < support else flags)
        for index in range(support + 10)
    )
    origins = [
        array("i", (0, 1) if index < support else positions)
        for index in range(len(reads))
    ]
    frozen = [array("i", row) for row in origins]

    agreement, sources = select_frames(
        2,
        origins,
        reads,
        0,
        SampleRange(SampleFramePosition(0), SampleFramePosition(1)),
        6,
        CancellationToken(),
    )

    assert origins == frozen
    if recoverable and support >= 3:
        assert agreement.pcm == pcm
        assert len(sources) == 1
        assert {item.acquisition_id for item in sources[0].observations} == set(
            range(1, support + 1)
        )
        assert all(item.word_offset == 1 for item in sources[0].observations)
    else:
        assert not agreement.confirmed
        assert not sources


def test_ordered_partial_rows_do_not_block_six_clean_original_frames() -> None:
    pcm = b"\x11\x12\x21\x22\x31\x32\x41\x42"
    reads = tuple(
        WordRead(index + 1, 0, 0, pcm, bytes(4) if index < 6 else b"\0\1\0\0")
        for index in range(16)
    )
    maps = [
        PairMapping(
            array("i", (0, 1, 2, 3) if index < 10 else (0, UNKNOWN, UNKNOWN, 3)),
            {},
            0,
        )
        for index in range(16)
    ]
    cancel = CancellationToken()
    count, origins = order_words(reads, maps, 4, 6, cancel)
    assert count == 4

    agreement, sources = select_frames(
        count,
        origins,
        reads,
        0,
        SampleRange(SampleFramePosition(0), SampleFramePosition(2)),
        6,
        cancel,
    )

    assert agreement.pcm == pcm
    assert all(
        origin == mapping.positions
        for origin, mapping in zip(origins, maps, strict=True)
    )
    assert all(len(span.observations) >= 6 for span in sources)
