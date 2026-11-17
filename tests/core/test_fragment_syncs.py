"""Bounded fragment searches preserve every clean matching offset."""

import random

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.extraction.secure.fragments import WordRead, _syncs


def _read(identity: int, pcm: bytes, flags: bytes | None = None) -> WordRead:
    return WordRead(identity, 0, 0, pcm, flags or bytes(len(pcm) // 2))


def _all_matches(
    reference: WordRead,
    observed: WordRead,
    a: int,
    b: int,
    words: int,
    maximum_skip: int,
) -> list[tuple[int, int]]:
    """Compare every pair directly, independently of the production hash index."""
    matches = []
    for right in range(maximum_skip + 1):
        for left in range(maximum_skip + 1):
            if not left and not right:
                continue
            if a + left + words > reference.words or b + right + words > observed.words:
                continue
            if any(reference.flags[a + left : a + left + words]) or any(
                observed.flags[b + right : b + right + words]
            ):
                continue
            if (
                reference.pcm[2 * (a + left) : 2 * (a + left + words)]
                == observed.pcm[2 * (b + right) : 2 * (b + right + words)]
            ):
                matches.append((left, right))
    return matches


@pytest.mark.parametrize("seed", range(80))
def test_matching_offsets_equal_an_independent_pairwise_search(seed: int) -> None:
    rng = random.Random(seed + 4819)
    words = rng.choice((8, 16, 32))
    maximum_skip = rng.choice((64, 128))
    lengths = (rng.randrange(360), rng.randrange(360))
    pattern = rng.randbytes(rng.choice((2, 8, 64, 512)))
    data = [
        (pattern * (1 + length * 2 // len(pattern)))[: length * 2] for length in lengths
    ]
    if seed % 4 == 0:
        data[1] = rng.randbytes(lengths[1] * 2)
    flags = [
        bytes(int(seed % 3 == 0 and rng.random() < 0.025) for _ in range(length))
        for length in lengths
    ]
    reference, observed = (
        _read(index + 1, data[index], flags[index]) for index in (0, 1)
    )
    a, b = (rng.randrange(length + 1) for length in lengths)
    before = (reference, observed)

    result = _syncs(
        reference,
        observed,
        a,
        b,
        CancellationToken(),
        words=words,
        maximum_skip=maximum_skip,
    )

    assert result == _all_matches(reference, observed, a, b, words, maximum_skip)
    assert (reference, observed) == before


@pytest.mark.parametrize("flagged_read", [0, 1])
@pytest.mark.parametrize("words", [8, 16, 32])
def test_c2_flag_at_the_last_search_word_excludes_that_fragment(
    flagged_read: int, words: int
) -> None:
    rng = random.Random(73921)
    prefix = rng.randbytes(128 * 2)
    key = rng.randbytes(words * 2)
    data = prefix + key
    reads = [_read(1, data), _read(2, data)]
    flags = bytearray(len(data) // 2)
    flags[-1] = 1
    reads[flagged_read] = _read(flagged_read + 1, data, bytes(flags))

    matches = _syncs(
        reads[0], reads[1], 0, 0, CancellationToken(), words=words, maximum_skip=128
    )

    assert (127, 127) in matches
    assert (128, 128) not in matches
    assert matches == _all_matches(reads[0], reads[1], 0, 0, words, 128)


class _CancelAtCheck(CancellationToken):
    def __init__(self, at: int) -> None:
        super().__init__()
        self.at = at
        self.checks = 0

    def check(self) -> None:
        self.checks += 1
        if self.checks == self.at:
            self.cancel()
        super().check()


@pytest.mark.parametrize("at", [1, 2, 3])
def test_cancellation_before_between_and_after_maximum_repetitive_search(
    at: int,
) -> None:
    reference, observed = (_read(index, bytes(320)) for index in (1, 2))
    cancel = _CancelAtCheck(at)

    with pytest.raises(JobCancelled):
        _syncs(reference, observed, 0, 0, cancel, maximum_skip=128)

    assert cancel.checks == at
