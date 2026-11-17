"""Original-coordinate admission has one contract for initial and later maps."""

import random
from array import array

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.extraction.secure.fragments import (
    DELETED,
    UNAVAILABLE,
    UNKNOWN,
    PairMapping,
)
from openaudiocopy.core.extraction.secure.mapping import combine_mappings


def _valid(mapping: PairMapping, source_words: int) -> bool:
    """Enumerate occupied original slots independently of the vectorized code."""
    used = set()
    for position in mapping.positions:
        if position in (UNKNOWN, DELETED, UNAVAILABLE):
            continue
        if not 0 <= position < source_words or position in used:
            return False
        used.add(position)
    for boundary, (first, count) in mapping.insertions.items():
        if not 0 <= boundary <= len(mapping.positions):
            return False
        if first < 0 or count < 0 or first + count > source_words:
            return False
        for position in range(first, first + count):
            if position in used:
                return False
            used.add(position)
    return True


def _scalar_merge(
    left: PairMapping | None, right: PairMapping, source_words: int
) -> PairMapping | None:
    if source_words < 0 or not _valid(right, source_words):
        return None
    if left is None:
        return PairMapping(
            array("i", right.positions),
            dict(right.insertions),
            right.discontinuities,
            right.ambiguous,
            right.ordering_conflicts,
        )
    if len(left.positions) != len(right.positions) or not _valid(left, source_words):
        return None

    positions = array("i", left.positions)
    for index, position in enumerate(right.positions):
        if positions[index] == UNKNOWN:
            positions[index] = position
        elif position != UNKNOWN and positions[index] != position:
            return None
    insertions = dict(left.insertions)
    for boundary, insertion in right.insertions.items():
        if boundary in insertions and insertions[boundary] != insertion:
            return None
        insertions[boundary] = insertion

    conflicts = []
    for first, last in sorted((*left.ordering_conflicts, *right.ordering_conflicts)):
        if conflicts and first <= conflicts[-1][1]:
            conflicts[-1] = (conflicts[-1][0], max(last, conflicts[-1][1]))
        else:
            conflicts.append((first, last))
    result = PairMapping(
        positions,
        insertions,
        max(left.discontinuities, right.discontinuities),
        left.ambiguous or right.ambiguous,
        tuple(conflicts),
    )
    return result if _valid(result, source_words) else None


def _snapshot(
    mapping: PairMapping,
) -> tuple[bytes, dict[int, tuple[int, int]], int, bool, tuple[tuple[int, int], ...]]:
    return (
        mapping.positions.tobytes(),
        dict(mapping.insertions),
        mapping.discontinuities,
        mapping.ambiguous,
        mapping.ordering_conflicts,
    )


@pytest.mark.parametrize("seed", range(80))
def test_admission_equals_scalar_contract_without_mutating_originals(seed: int) -> None:
    rng = random.Random(230761 + seed)
    length = (0, 1, 31, 1023, 1024, 1025, 4097, 96000)[seed % 8]
    values = [rng.choice((UNKNOWN, UNAVAILABLE, DELETED, i)) for i in range(length)]
    changes = [value if rng.random() < 0.6 else UNKNOWN for value in values]
    if changes and seed % 3 == 0:
        changes[rng.randrange(length)] = 21349
    if seed % 5 == 0:
        changes = changes[: length // 2]
    # Keep colliding insertions: the oracle must reject actual source reuse,
    # rather than make random fixtures avoid the newly enforced invariant.
    inserts = {3: (5, 2)} if seed % 4 else {}
    left = PairMapping(array("i", values), inserts, seed % 3, bool(seed % 2))
    right = PairMapping(
        array("i", changes),
        {3: (6 if seed % 7 == 0 else 5, 2), 9: (11, 2)} if inserts else {},
        seed % 4,
        bool(seed % 3),
    )
    current = None if seed % 9 == 0 else left
    before = (_snapshot(left), _snapshot(right))
    expected = _scalar_merge(current, right, length + 64)
    result = combine_mappings(
        current, right, CancellationToken(), source_words=length + 64
    )
    assert result == expected
    if result is not None:
        if result.positions:
            result.positions[0] = 333
        result.insertions[100] = (101, 3)
    assert before == (_snapshot(left), _snapshot(right))


@pytest.mark.parametrize("old", [UNKNOWN, DELETED, UNAVAILABLE, 21])
@pytest.mark.parametrize("new", [UNKNOWN, DELETED, UNAVAILABLE, 21, 22])
def test_only_unknown_positions_can_be_replaced(old: int, new: int) -> None:
    left = PairMapping(array("i", [old]), {}, 0)
    right = PairMapping(array("i", [new]), {}, 0)
    result = combine_mappings(left, right, CancellationToken(), source_words=23)
    if old in (UNKNOWN, new) or new == UNKNOWN:
        assert result is not None
        assert result.positions.tolist() == [new if old == UNKNOWN else old]
    else:
        assert result is None


@pytest.mark.parametrize("initial", [False, True])
@pytest.mark.parametrize(
    ("positions", "insertions", "source_words"),
    [
        ([-4], {}, 4),
        ([4], {}, 4),
        ([1, 1], {}, 4),
        ([UNKNOWN], {-1: (0, 1)}, 4),
        ([UNKNOWN], {2: (0, 1)}, 4),
        ([UNKNOWN], {0: (-1, 1)}, 4),
        ([UNKNOWN], {0: (0, -1)}, 4),
        ([UNKNOWN], {0: (3, 2)}, 4),
        ([1], {0: (1, 1)}, 4),
        ([UNKNOWN], {0: (0, 2), 1: (1, 2)}, 4),
        ([], {}, -1),
    ],
)
def test_invalid_original_coordinates_never_enter_admission(
    initial: bool,
    positions: list[int],
    insertions: dict[int, tuple[int, int]],
    source_words: int,
) -> None:
    candidate = PairMapping(array("i", positions), insertions, 0)
    current = (
        None if initial else PairMapping(array("i", [UNKNOWN]) * len(positions), {}, 0)
    )
    before = _snapshot(candidate)
    assert (
        combine_mappings(
            current, candidate, CancellationToken(), source_words=source_words
        )
        is None
    )
    assert _snapshot(candidate) == before


@pytest.mark.parametrize("reverse", [False, True])
def test_unequal_reference_geometry_is_refused(reverse: bool) -> None:
    left = PairMapping(array("i", [0, 1]), {}, 0)
    right = PairMapping(array("i", [0, 1, 2]), {}, 0)
    if reverse:
        left, right = right, left
    assert combine_mappings(left, right, CancellationToken(), source_words=3) is None


def test_empty_mapping_and_zero_length_insertion_are_empty_evidence() -> None:
    candidate = PairMapping(array("i"), {0: (0, 0)}, 0)
    result = combine_mappings(None, candidate, CancellationToken(), source_words=0)
    assert result is not None
    assert result == candidate
    assert result is not candidate
    assert result.positions is not candidate.positions
    assert result.insertions is not candidate.insertions


def test_admission_retains_all_ordering_diagnostics() -> None:
    left = PairMapping(array("i", [0, UNKNOWN, UNKNOWN]), {}, 1, False, ((0, 2),))
    right = PairMapping(array("i", [UNKNOWN, 1, 2]), {}, 2, True, ((1, 3),))
    result = combine_mappings(left, right, CancellationToken(), source_words=3)
    assert result == PairMapping(array("i", [0, 1, 2]), {}, 2, True, ((0, 3),))


class _CancelAtCheck(CancellationToken):
    def __init__(self, at: int) -> None:
        super().__init__()
        self.at = at
        self.calls = 0

    def check(self) -> None:
        self.calls += 1
        if self.calls == self.at:
            self.cancel()
        super().check()


@pytest.mark.parametrize("at", [1, 2, 3])
@pytest.mark.parametrize("initial", [False, True])
def test_admission_cancellation_never_mutates_originals(at: int, initial: bool) -> None:
    left = PairMapping(array("i", [UNKNOWN]) * 96000, {}, 0)
    right = PairMapping(array("i", range(96000)), {}, 0)
    before = (_snapshot(left), _snapshot(right))
    cancel = _CancelAtCheck(at)
    with pytest.raises(JobCancelled):
        combine_mappings(None if initial else left, right, cancel, source_words=96000)
    assert cancel.calls == at
    assert (_snapshot(left), _snapshot(right)) == before


@pytest.mark.parametrize(
    "invalid",
    [
        PairMapping(array("i", [4]), {}, 0),
        PairMapping(array("i", [UNKNOWN]), {0: (3, 2)}, 0),
        PairMapping(array("i", [1]), {0: (1, 1)}, 0),
    ],
)
def test_invalid_retained_evidence_cannot_survive_an_empty_addition(
    invalid: PairMapping,
) -> None:
    addition = PairMapping(array("i", [UNKNOWN]), {}, 0)
    before = _snapshot(invalid)
    assert (
        combine_mappings(invalid, addition, CancellationToken(), source_words=4) is None
    )
    assert _snapshot(invalid) == before


def test_insertions_at_both_reference_edges_keep_distinct_original_slots() -> None:
    candidate = PairMapping(array("i", [2, 3]), {0: (0, 2), 2: (4, 2)}, 2)
    result = combine_mappings(None, candidate, CancellationToken(), source_words=6)
    assert result is not None
    assert result == candidate
    assert result.positions is not candidate.positions
    assert result.insertions is not candidate.insertions
