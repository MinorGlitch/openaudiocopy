"""A long sync must not discard qualified exact pieces before its start."""

import random
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.secure.fragments import UNKNOWN, WordRead, map_read
from openaudiocopy.core.extraction.secure.positions import word_positions


def _pair(length: int = 31) -> tuple[WordRead, WordRead]:
    pcm = random.Random(88327).randbytes(500 * 2)
    changed = bytearray(pcm)
    for word in (31, *range(32 + length, 75)):
        changed[word * 2] ^= 0x55
    reference = WordRead(1, 0, 0, pcm, bytes(500))
    observed = WordRead(2, 0, 0, bytes(changed), bytes(500))
    return reference, observed


@pytest.mark.parametrize("length", [16, 24, 31])
@pytest.mark.parametrize("reverse", [False, True])
def test_exact_pieces_before_a_long_anchor_keep_their_original_positions(
    length: int, reverse: bool
) -> None:
    reference, observed = _pair(length)
    if reverse:
        reference, observed = observed, reference
    before = reference, observed

    mapping = map_read(reference, observed, CancellationToken())

    assert mapping.positions[:31] == word_positions(0, 31)
    assert mapping.positions[31] == UNKNOWN
    assert mapping.positions[32 : 32 + length] == word_positions(32, 32 + length)
    assert all(position == UNKNOWN for position in mapping.positions[32 + length : 75])
    assert mapping.positions[75:] == word_positions(75, 500)
    assert mapping.ambiguous  # Unplaced interiors still require the ordering pass.
    assert not mapping.discontinuities
    assert not mapping.insertions
    assert (reference, observed) == before
    for index, position in enumerate(mapping.positions):
        if position >= 0:
            assert (
                reference.pcm[index * 2 : index * 2 + 2]
                == observed.pcm[position * 2 : position * 2 + 2]
            )


@pytest.mark.parametrize("length", [1, 2, 3, 7, 8, 15])
def test_qualified_shorter_keys_refine_exact_islands_before_longer_matches(
    length: int,
) -> None:
    reference, observed = _pair(length)

    mapping = map_read(reference, observed, CancellationToken())

    assert mapping.positions[31] == UNKNOWN
    assert mapping.positions[32 : 32 + length] == word_positions(32, 32 + length)
    assert all(position == UNKNOWN for position in mapping.positions[32 + length : 75])
    assert mapping.positions[75:] == word_positions(75, 500)


def test_a_competing_short_piece_offset_preserves_the_unknown_gap() -> None:
    reference, observed = _pair()
    changed = bytearray(observed.pcm)
    changed[49 * 2 : 65 * 2] = reference.pcm[32 * 2 : 48 * 2]
    repeated = replace(observed, pcm=bytes(changed))

    mapping = map_read(reference, repeated, CancellationToken())

    assert all(position == UNKNOWN for position in mapping.positions[31:75])
    assert mapping.positions[75:] == word_positions(75, 500)


def test_c2_marked_short_pieces_do_not_add_positions() -> None:
    reference, observed = _pair()
    flags = bytearray(observed.flags)
    flags[32:63] = bytes([1]) * 31
    observed = replace(observed, flags=bytes(flags))

    mapping = map_read(reference, observed, CancellationToken())

    assert all(position == UNKNOWN for position in mapping.positions[31:75])
    assert mapping.positions[75:] == word_positions(75, 500)


@pytest.mark.parametrize("shift", [1, 2])
def test_compensated_word_loss_cannot_be_read_as_a_same_position_piece(
    shift: int,
) -> None:
    reference, observed = _pair()
    changed = bytearray(observed.pcm)
    changed[32 * 2 : (63 - shift) * 2] = reference.pcm[(32 + shift) * 2 : 63 * 2]
    shifted = replace(observed, pcm=bytes(changed))

    mapping = map_read(reference, shifted, CancellationToken())

    assert all(position == UNKNOWN for position in mapping.positions[31:75])
    assert mapping.positions[75:] == word_positions(75, 500)
