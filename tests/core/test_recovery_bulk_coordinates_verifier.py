"""Bulk coordinate work retains the scalar original-word contract."""

import random
from array import array

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.extraction.secure import fragments
from openaudiocopy.core.extraction.secure.fragments import (
    DELETED,
    SYNC_WORDS,
    UNAVAILABLE,
    UNKNOWN,
    PairMapping,
    WordRead,
)
from openaudiocopy.core.extraction.secure.positions import offset_positions


@pytest.mark.parametrize("length", [0, 1, 31, 1023, 1024, 1025, 8193, 96_000])
@pytest.mark.parametrize("offset", [0, 1, 1176, 96_000])
def test_offset_matches_scalar_and_retains_ownership(length: int, offset: int) -> None:
    rng = random.Random(413 + length)
    positions = array(
        "i", (rng.choice((UNKNOWN, DELETED, UNAVAILABLE, i)) for i in range(length))
    )
    before = positions.tobytes()
    expected = array("i", (p + offset if p >= 0 else p for p in positions))
    actual = offset_positions(positions, offset, CancellationToken())
    assert actual == expected
    assert positions.tobytes() == before
    assert actual is not positions
    if actual:
        actual[0] = 47
        assert positions.tobytes() == before


@pytest.mark.parametrize("reference_start", [0, 1, 31, 32, 1023, 1024, 1025, 4097])
@pytest.mark.parametrize("observed_start", [0, 13, 1025])
def test_fragment_coordinate_assembly_matches_scalar(
    reference_start: int,
    observed_start: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    words = 8192
    reference = WordRead(1, 0, 0, bytes(words * 2), bytes(words))
    observed = WordRead(2, 0, 0, bytes(words * 2), bytes(words))
    reference_end = reference_start + SYNC_WORDS
    observed_end = observed_start + SYNC_WORDS
    rng = random.Random(reference_start * 17 + observed_start)
    suffix = PairMapping(
        array(
            "i",
            (
                rng.choice(
                    (UNKNOWN, DELETED, UNAVAILABLE, i % (words - observed_start))
                )
                for i in range(words - reference_start)
            ),
        ),
        {17: (25, 2)},
        2,
        True,
        ((3, 9),),
    )
    prefix = PairMapping(
        array(
            "i",
            (
                rng.choice((UNKNOWN, DELETED, UNAVAILABLE, i % observed_end))
                for i in range(reference_end)
            ),
        ),
        {0: (0, 1), reference_end: (0, 1), SYNC_WORDS: (2, 1)},
        1,
        False,
        ((0, 5),),
    )
    suffix_before = suffix.positions.tobytes()
    prefix_before = prefix.positions.tobytes()
    answers = iter((suffix, prefix))
    monkeypatch.setattr(fragments, "map_read", lambda *_: next(answers))
    actual = fragments.map_from_fragment(
        reference,
        observed,
        reference_start,
        observed_start,
        CancellationToken(),
    )
    expected = array("i", [UNKNOWN]) * words
    for index, position in enumerate(suffix.positions, reference_start):
        expected[index] = observed_start + position if position >= 0 else position
    for index in range(reference_start):
        position = prefix.positions[reference_end - index - 1]
        expected[index] = observed_end - position - 1 if position >= 0 else position

    assert actual.positions == expected
    expected_insertions = {reference_start + 17: (observed_start + 25, 2)}
    if reference_start:
        expected_insertions[reference_start] = (observed_end - 3, 1)
    assert actual.insertions == expected_insertions
    assert actual.discontinuities == 3
    assert actual.ambiguous
    assert actual.ordering_conflicts == ((reference_start + 3, reference_start + 9),)
    assert suffix.positions.tobytes() == suffix_before
    assert prefix.positions.tobytes() == prefix_before


class CancelDuringTranslation(CancellationToken):
    def __init__(self) -> None:
        super().__init__()
        self.checks = 0

    def check(self) -> None:
        self.checks += 1
        if self.checks == 3:
            self.cancel()
        super().check()


def test_large_translation_remains_cancellable_without_mutating_input() -> None:
    positions = array("i", range(96_000))
    before = positions.tobytes()
    cancel = CancelDuringTranslation()
    with pytest.raises(JobCancelled):
        offset_positions(positions, 1176, cancel)
    assert cancel.checks == 3
    assert positions.tobytes() == before
