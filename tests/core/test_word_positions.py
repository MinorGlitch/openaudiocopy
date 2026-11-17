"""Coordinate allocation preserves mapping values and never shares mutable arrays."""

import random
import struct
from array import array
from typing import cast

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.secure import fragments
from openaudiocopy.core.extraction.secure.fragments import UNKNOWN, WordRead
from openaudiocopy.core.extraction.secure.frame_sources import _unanimous_span
from openaudiocopy.core.extraction.secure.positions import (
    MAX_PACKET_WORDS,
    word_positions,
)


def test_position_ranges_match_direct_integer_array_construction() -> None:
    rng = random.Random(731)
    ranges = [(0, 0), (0, MAX_PACKET_WORDS), (MAX_PACKET_WORDS, MAX_PACKET_WORDS)]
    for _ in range(100):
        first = rng.randrange(MAX_PACKET_WORDS + 1)
        ranges.append((first, rng.randrange(first, MAX_PACKET_WORDS + 1)))

    for first, end in ranges:
        result = word_positions(first, end)
        expected = array("i", range(first, end))
        assert result.typecode == expected.typecode
        assert result == expected
        assert result.tobytes() == expected.tobytes()


def test_returned_positions_are_independent_mutable_copies() -> None:
    first = word_positions(120, 152)
    second = word_positions(120, 152)
    first[0] = UNKNOWN
    second.reverse()
    first.extend((42, 43))

    assert first[0] == UNKNOWN
    assert second == array("i", range(151, 119, -1))
    assert word_positions(120, 152) == array("i", range(120, 152))
    assert word_positions(119, 153) == array("i", range(119, 153))


@pytest.mark.parametrize(
    ("first", "end"),
    [
        (-1, 10),
        (0, -1),
        (5, 4),
        (0, MAX_PACKET_WORDS + 1),
        (MAX_PACKET_WORDS + 1, MAX_PACKET_WORDS + 1),
        (False, 1),
        (0, True),
        (0.0, 2),
        (0, 2.0),
        ("0", 2),
        (0, None),
    ],
)
def test_position_ranges_reject_invalid_bounds(first: object, end: object) -> None:
    with pytest.raises(ValueError, match="packet bounds"):
        word_positions(cast(int, first), cast(int, end))


def _read(values: list[int], *, flagged: bool) -> WordRead:
    flags = bytearray(len(values))
    if flagged:
        flags[512:516] = b"\x01" * 4
    return WordRead(
        acquisition_id=1,
        read_start=0,
        word_offset=0,
        pcm=struct.pack(f"<{len(values)}H", *values),
        flags=bytes(flags),
    )


@pytest.mark.parametrize("fault", ["clean", "replacement", "omission", "repeat"])
@pytest.mark.parametrize("flagged", [False, True])
@pytest.mark.parametrize("periodic", [False, True])
def test_pair_mapping_matches_original_position_allocation(
    fault: str, flagged: bool, periodic: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    rng = random.Random(8419)
    values = [rng.randrange(65536) for _ in range(4096)]
    if periodic:
        values = (values[:31] * 133)[:4096]
    changed = values.copy()
    if fault == "replacement":
        changed[512:516] = [word ^ 0x4000 for word in changed[512:516]]
    elif fault == "omission":
        del changed[1024:1031]
    elif fault == "repeat":
        changed[1400:1400] = changed[1395:1400]
    reference = _read(values, flagged=flagged)
    observed = _read(changed, flagged=flagged)
    actual = fragments.map_read(reference, observed, CancellationToken())

    def original_positions(start: int, end: int) -> array[int]:
        return array("i", range(start, end))

    monkeypatch.setattr(fragments, "word_positions", original_positions)
    expected = fragments.map_read(reference, observed, CancellationToken())
    assert actual == expected


def test_truncated_mapping_at_packet_limit_is_not_a_unanimous_span() -> None:
    read = WordRead(
        acquisition_id=1,
        read_start=0,
        word_offset=0,
        pcm=bytes(MAX_PACKET_WORDS * 2),
        flags=bytes(MAX_PACKET_WORDS),
    )
    origin = array("i", [MAX_PACKET_WORDS - 2, MAX_PACKET_WORDS - 1, UNKNOWN, UNKNOWN])

    assert _unanimous_span((read,), [origin], index=0, frames=2) is None
