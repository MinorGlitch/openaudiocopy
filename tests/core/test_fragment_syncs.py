"""Bounded fragment searches preserve every clean matching offset."""

import random
from collections import Counter

import pytest
from openaudiocopy_kernels import competing_fragment, matching_word_prefix

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.extraction.secure.fragments import (
    WordRead,
    _common_words,
    _syncs,
)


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


@pytest.mark.parametrize("words", [8, 16, 32])
def test_competing_fragments_match_explicit_partner_counts(words: int) -> None:
    rng = random.Random(128 + words)
    outcomes = set()
    for index in range(30):
        count = 24 + words
        data = rng.randbytes(count * 2)
        if index % 3 == 0:
            data = b"ab" * count
        shifted = rng.choice([0, 1, 3, 4])
        other = data[shifted * 2 :] + data[: shifted * 2]
        flags = bytes(index % 4 == 0 and rng.random() < 0.1 for _ in range(count))
        left, right = _read(1, data), _read(2, other, flags)
        pairs = _all_matches(left, right, 0, 0, words, 24)
        left_counts = Counter(a for a, b in pairs)
        right_counts = Counter(b for a, b in pairs)
        expected = None
        for a, b in pairs:
            if a == b:
                continue
            if expected is None:
                expected = False
            if left_counts[a] == right_counts[b] == 1 and any(
                not flags[i] and data[2 * i : 2 * i + 2] != other[2 * i : 2 * i + 2]
                for i in range(a, a + words)
            ):
                expected = True
                break
        outcomes.add(expected)
        assert competing_fragment(data, left.flags, other, flags, words) is expected

    assert outcomes == {None, False, True}


@pytest.mark.parametrize("length", [0, 1, 31, 32, 511, 512, 513, 1024, 1025])
def test_matching_word_prefix_counts_complete_words(length: int) -> None:
    words = b"\x82\x31" * length
    for mismatch in (b"\x00\x31", b"\x82\x00"):
        left = b"abcd" + words + b"\x82\x31"
        right = b"ef" + words + mismatch
        assert _common_words(left, right, 2, 1, CancellationToken()) == length
        assert matching_word_prefix(left, right, 2, 1, 512) == min(length, 512)
    assert _common_words(words, words + b"xx", 0, 0, CancellationToken()) == length


def test_matching_word_prefix_checks_cancel_between_batches() -> None:
    class StopAtSecondBatch(CancellationToken):
        calls = 0

        def check(self) -> None:
            self.calls += 1
            if self.calls == 2:
                self.cancel()
            super().check()

    audio = bytes(8192)
    with pytest.raises(JobCancelled):
        _common_words(audio, audio, 0, 0, StopAtSecondBatch())


def test_matching_word_prefix_rejects_out_of_bounds_offsets() -> None:
    with pytest.raises(ValueError):
        matching_word_prefix(b"ab", b"cd", 2, 0, 512)
    with pytest.raises(ValueError):
        matching_word_prefix(b"ab", b"cd", 0, 2, 512)
