"""Batched coordinate checks agree with scalar semantics across packet boundaries."""

import random
from array import array

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.secure.fragments import DELETED, UNAVAILABLE, UNKNOWN
from openaudiocopy.core.extraction.secure.read_positions import (
    OrderedReadPositions,
    _merge_positions,
    _offset,
)
from openaudiocopy.core.models.units import SectorAddress


def scalar_offset(positions: array[int], words: int) -> tuple[bool, int | None]:
    offset = None
    for index, position in enumerate(positions):
        if position in (UNKNOWN, UNAVAILABLE):
            continue
        if not 0 <= position < words:
            return False, None
        current = position - index
        if offset is not None and offset != current:
            return False, None
        offset = current
    for index, position in enumerate(positions):
        if position == UNAVAILABLE and (offset is None or 0 <= index + offset < words):
            return False, None
    return True, offset


@pytest.mark.parametrize("length", [0, 1, 1023, 1024, 1025, 2049, 96000])
@pytest.mark.parametrize("shift", [-1025, -1, 0, 1, 1025])
def test_constant_offset_with_unknowns_and_unavailable_ends(
    length: int, shift: int
) -> None:
    words = length + 17
    randomizer = random.Random(length + shift)
    positions = array("i")
    for index in range(length):
        if randomizer.randrange(7) == 0:
            position = UNKNOWN
        elif 0 <= index + shift < words:
            position = index + shift
        else:
            position = UNAVAILABLE
        positions.append(position)
    before = positions.tobytes()
    assert _offset(positions, words, CancellationToken()) == scalar_offset(
        positions, words
    )
    assert positions.tobytes() == before


@pytest.mark.parametrize("index", [0, 1023, 1024, 1025, 2048])
@pytest.mark.parametrize(
    "value", [DELETED, -4, -2147483648, 2147483647, UNAVAILABLE, UNKNOWN, 17]
)
def test_invalid_or_missing_coordinate_at_batch_boundary(
    index: int, value: int
) -> None:
    positions = array("i", range(2049))
    positions[index] = value
    assert _offset(positions, 2049, CancellationToken()) == scalar_offset(
        positions, 2049
    )


def test_all_unknown_and_unavailable_have_different_meanings() -> None:
    assert _offset(array("i", [UNKNOWN]) * 2049, 5, CancellationToken()) == (True, None)
    assert _offset(array("i", [UNAVAILABLE]) * 2049, 5, CancellationToken()) == (
        False,
        None,
    )


class CountingCancellation(CancellationToken):
    def __init__(self, fail_at: int) -> None:
        super().__init__()
        self.calls = 0
        self.fail_at = fail_at

    def check(self) -> None:
        self.calls += 1
        if self.calls == self.fail_at:
            self.cancel()
        super().check()


@pytest.mark.parametrize("check", [1, 2, 3, 4, 6])
def test_cancellation_is_checked_during_both_validation_passes(check: int) -> None:
    positions = array("i", range(2049))
    cancel = CountingCancellation(check)
    with pytest.raises(JobCancelled):
        _offset(positions, 2049, cancel)
    assert cancel.calls == check
    assert positions == array("i", range(2049))


@pytest.mark.parametrize(
    "left_words,right_words", [(2049, 1025), (1025, 2049), (3000, 2049)]
)
def test_merge_unequal_prefixes_ends_at_the_incoming_partial_batch(
    left_words: int, right_words: int
) -> None:
    block = ReadBlock("disc", SectorAddress(0), bytes(12000), 1, True)
    before = array("i", range(left_words))
    before[min(left_words, right_words) - 1] = UNKNOWN
    after = array("i", range(right_words))
    left = OrderedReadPositions(0, left_words, {1: before}, (block,))
    right = OrderedReadPositions(0, right_words, {1: after}, (block,))
    saved_before, saved_after = before.tobytes(), after.tobytes()

    result = _merge_positions(left, right, [block], CancellationToken())

    assert result is not None
    assert result.rows[1] == array("i", range(max(left_words, right_words)))
    assert before.tobytes() == saved_before
    assert after.tobytes() == saved_after
    assert result.rows[1] is not before and result.rows[1] is not after
