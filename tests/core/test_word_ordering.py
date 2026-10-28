"""Placement evidence determines length without borrowing sample-value votes."""

import random
from array import array
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.secure.fragments import UNKNOWN, WordRead, map_read
from openaudiocopy.core.extraction.secure.word_consensus import order_words

PCM = random.Random(17031).randbytes(2356)


@pytest.mark.parametrize("unknown_placement", ["none", "whole_read", "suffix"])
def test_unknown_placement_cannot_make_a_minority_insertion_win(
    unknown_placement: str,
) -> None:
    omitted = PCM[:1000] + PCM[1004:]
    reads = [
        WordRead(index + 1, 0, 0, omitted, bytes(len(omitted) // 2))
        for index in range(3)
    ]
    reads.extend(
        WordRead(index + 4, 0, 0, PCM, bytes(len(PCM) // 2)) for index in range(6)
    )
    cancel = CancellationToken()
    maps = [map_read(reads[0], read, cancel) for read in reads]
    unplaced_reads = 0

    if unknown_placement == "whole_read":
        unplaced_reads = 7
    elif unknown_placement == "suffix":
        for index in range(7):
            reads.append(replace(reads[0], acquisition_id=index + 10))
            positions = array("i", range(500))
            positions.extend([UNKNOWN] * (reads[0].words - 500))
            maps.append(replace(maps[0], positions=positions, ambiguous=True))

    word_count, origins = order_words(
        tuple(reads),
        maps,
        1176,
        6,
        cancel,
        unplaced_reads=unplaced_reads,
    )

    if unknown_placement == "none":
        assert word_count == 1176
        assert all(origin[500:502] == array("i", [500, 501]) for origin in origins[3:])
    else:
        # Six votes for an insertion cannot beat three absences and seven unknowns.
        assert word_count == 500
        assert all(len(origin) == 500 for origin in origins)


@pytest.mark.parametrize("reverse", [False, True])
def test_tied_insertion_lengths_do_not_emit_an_uncertain_suffix(reverse: bool) -> None:
    short = PCM[:1000] + PCM[1004:]
    reads = [
        WordRead(index + 1, 0, 0, short, bytes(len(short) // 2)) for index in range(8)
    ]
    reads.extend(
        WordRead(index + 9, 0, 0, PCM, bytes(len(PCM) // 2)) for index in range(8)
    )

    if reverse:
        reads.reverse()

    cancel = CancellationToken()
    maps = [map_read(reads[0], read, cancel) for read in reads]
    word_count, origins = order_words(tuple(reads), maps, 1176, 6, cancel)

    assert word_count == 500
    assert all(len(origin) == 500 for origin in origins)
