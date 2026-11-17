"""Detached starts require source positions, not just a long output buffer."""

import random
from array import array
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.secure.bridges import ordered_reference_prefix
from openaudiocopy.core.extraction.secure.fragments import (
    PairMapping,
    WordRead,
    map_read,
)


@pytest.mark.parametrize("change", ["insertion", "deletion"])
def test_prefix_stops_where_confirmed_order_differs_from_reference(change: str) -> None:
    pcm = random.Random(4829).randbytes(400)
    reference = WordRead(1, 0, 0, pcm, bytes(200))
    if change == "insertion":
        changed = pcm[:100] + b"\x18\x40\x9d\x20" + pcm[100:]
    else:
        changed = pcm[:100] + pcm[104:]
    reads = (reference,) + tuple(
        replace(
            reference, acquisition_id=index, pcm=changed, flags=bytes(len(changed) // 2)
        )
        for index in range(2, 17)
    )
    cancel = CancellationToken()
    maps = [PairMapping(array("i", range(200)), {}, 0)]
    maps.extend(map_read(reference, read, cancel) for read in reads[1:])

    assert ordered_reference_prefix(reads, maps, 6, 0, cancel) == 50


def test_unplaced_originals_remain_in_the_prefix_majority() -> None:
    pcm = random.Random(17319).randbytes(400)
    reads = tuple(WordRead(index, 0, 0, pcm, bytes(200)) for index in range(1, 7))
    maps = [PairMapping(array("i", range(200)), {}, 0) for _ in reads]

    assert ordered_reference_prefix(reads, maps, 6, 6, CancellationToken()) == 0
    assert ordered_reference_prefix(reads, maps, 6, 5, CancellationToken()) == 200
