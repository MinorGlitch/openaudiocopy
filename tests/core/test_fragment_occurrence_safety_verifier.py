"""Occurrence-list searches agree with an independent Cartesian enumeration."""

import random
from array import array

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.secure.fragments import (
    SYNC_WORDS,
    WordRead,
    _matching_pieces,
    _syncs,
)


def _cartesian_matches(
    reference: WordRead,
    observed: WordRead,
    a: int,
    b: int,
    words: int,
    maximum_skip: int,
) -> list[tuple[int, int]]:
    first = [
        (left, reference.pcm[2 * (a + left) : 2 * (a + left + words)])
        for left in range(min(maximum_skip, reference.words - a - words) + 1)
        if not any(reference.flags[a + left : a + left + words])
    ]
    second = [
        (right, observed.pcm[2 * (b + right) : 2 * (b + right + words)])
        for right in range(min(maximum_skip, observed.words - b - words) + 1)
        if not any(observed.flags[b + right : b + right + words])
    ]
    return [
        (left, right)
        for right, right_key in second
        for left, left_key in first
        if (left or right) and left_key == right_key
    ]


def _cartesian_pieces(
    reference: WordRead, observed: WordRead, a: int, b: int
) -> list[tuple[int, int]]:
    best: set[tuple[int, int]] = set()
    for words in (16, 8, 4, 2, 1):
        pairs = _cartesian_matches(reference, observed, a, b, words, 128)
        occurrences: dict[bytes, tuple[set[int], set[int]]] = {}
        for left, right in pairs:
            key = reference.pcm[2 * (a + left) : 2 * (a + left + words)]
            indices = occurrences.setdefault(key, (set(), set()))
            indices[0].add(left)
            indices[1].add(right)
        if any(first != second for first, second in occurrences.values()):
            return sorted(best)
        matches = {
            (next(iter(first)),) * 2
            for first, _ in occurrences.values()
            if len(first) == 1
        }
        # Count covered reference slots directly rather than reuse interval math.
        covered = {index for left, _ in matches for index in range(left, left + words)}
        if len(covered) >= SYNC_WORDS:
            best.update(matches)
    return sorted(best)


def _case(seed: int) -> tuple[WordRead, WordRead, int, int]:
    rng = random.Random(401789 + seed)
    length = (0, 1, 15, 16, 31, 32, 63, 64, 128, 160, 256)[seed % 11]
    if seed % 6 == 0:
        values = [0] * length
    elif seed % 6 == 1:
        values = [index % 3 for index in range(length)]
    else:
        values = [rng.randrange(65536) for _ in range(length)]
    changed = values[:]
    if seed % 6 == 2:
        changed[::4] = [rng.randrange(65536) for _ in changed[::4]]
    elif seed % 6 == 3 and changed:
        changed = changed[1:] + changed[:1]
    elif seed % 6 == 4 and changed:
        changed = changed[:1] + changed[:-1]
    elif seed % 6 == 5 and changed:
        changed[len(changed) // 2] ^= 65535
    flags = bytearray(length)
    other_flags = bytearray(length)
    if seed % 5 == 0:
        for index in range(length):
            flags[index] = int(rng.random() < 0.08)
            other_flags[index] = int(rng.random() < 0.08)
    if seed % 13 == 0:
        other_flags[:] = b"\x01" * length
    a = 0 if seed % 4 else length // 3
    b = a if seed % 7 else a + 1
    return (
        WordRead(1, 0, 0, array("H", values).tobytes(), bytes(flags)),
        WordRead(2, 0, 0, array("H", changed).tobytes(), bytes(other_flags)),
        a,
        b,
    )


@pytest.mark.parametrize("seed", range(132))
def test_occurrence_lists_equal_cartesian_matching_and_repetition_veto(
    seed: int,
) -> None:
    reference, observed, a, b = _case(seed)
    before = (reference, observed)
    assert _matching_pieces(
        reference, observed, a, b, CancellationToken()
    ) == _cartesian_pieces(reference, observed, a, b)
    for words, maximum_skip in ((1, 0), (2, 7), (8, 64), (16, 128), (32, 64)):
        assert _syncs(
            reference,
            observed,
            a,
            b,
            CancellationToken(),
            words=words,
            maximum_skip=maximum_skip,
        ) == _cartesian_matches(reference, observed, a, b, words, maximum_skip)
    assert (reference, observed) == before
