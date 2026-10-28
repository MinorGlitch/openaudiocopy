"""Bulk word ordering preserves every decision and original observation coordinate."""

import random
from array import array

import pytest
import secure_order_reference as reference

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.secure.fragments import PairMapping, WordRead
from openaudiocopy.core.extraction.secure.word_consensus import order_words


@pytest.mark.parametrize("seed", range(40))
def test_ordered_spans_match_original_voter(seed: int) -> None:
    rng = random.Random(seed)
    words = 512
    reads = tuple(
        WordRead(
            i, 10, 0, bytes((words + (i > 0) * 32) * 2), bytes(words + (i > 0) * 32)
        )
        for i in range(16)
    )
    maps = []
    for i in range(16):
        positions = array("i", range(words))
        for _ in range(10):
            index = rng.randrange(200, 350)
            positions[index] = rng.choice([-1, -2, -3])
        insertions = {128: (128, 2)} if i >= seed % 8 else {}
        if i and seed % 3 == 0:
            insertions[words] = (words, 32)
        maps.append(PairMapping(positions, insertions, 1))
    args = (reads, maps, rng.choice([129, 255, 512, 530]), 6, CancellationToken())
    assert order_words(*args, unplaced_reads=seed % 17) == reference.order_words(
        *args, unplaced_reads=seed % 17
    )
