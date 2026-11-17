"""Repeated sample values cannot erase a uniquely matched two-word island."""

import random
from array import array

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.secure.fragments import UNKNOWN, WordRead, map_read


@pytest.mark.parametrize("seed", range(16))
@pytest.mark.parametrize("reverse", [False, True])
def test_duplicate_single_words_preserve_unique_two_word_coordinates(
    seed: int, reverse: bool
) -> None:
    values = random.Random(seed + 81279).sample(range(65536), 256)
    reference = array("H", values[:128])
    reference[10] = reference[1]
    observed = array("H", reference)
    for position in range(0, len(observed), 3):
        observed[position] = values[128 + position]
    reads = (
        WordRead(1, 0, 0, reference.tobytes(), bytes(len(reference))),
        WordRead(2, 0, 0, observed.tobytes(), bytes(len(observed))),
    )
    if reverse:
        reads = reads[::-1]

    result = map_read(*reads, CancellationToken())

    # Each duplicated value begins a different, unique two-word fragment.
    # The intervening substitutions prevent longer exact matching runs.
    for position in (1, 2, 10, 11):
        assert result.positions[position] == position
    assert all(result.positions[position] == UNKNOWN for position in range(0, 128, 3))
    assert not result.insertions
    assert result.discontinuities == 0
