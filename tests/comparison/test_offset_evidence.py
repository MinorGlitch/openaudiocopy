"""Independent agreement counts and damaged-repetition regression fixtures."""

import hashlib
import random
from pathlib import Path

import pytest
from splitting.test_split import write_audio

from openaudiocopy.application.comparison import compare_files
from openaudiocopy.core.comparison.anchor_scores import score_anchor
from openaudiocopy.core.comparison.model import (
    CompareOptions,
    OffsetAnalysis,
    OffsetStatus,
)
from openaudiocopy.core.comparison.offset_evidence import positioned_evidence
from openaudiocopy.core.comparison.offsets import detect_offset
from openaudiocopy.core.control import CancellationToken, JobCancelled


def periodic_pair(*, damaged: bool) -> tuple[bytes, bytes]:
    period = b"".join(i.to_bytes(4, "little") for i in range(1, 1782))
    first = (period * 3)[: 4000 * 4]
    second = bytearray(bytes(22 * 4) + first)
    if damaged:
        # Nine damaged frames erase exact +22 anchors in both probe directions.
        # The old exact-only candidate set retained only the repetition at -1759.
        for frame in (93, 556, 1225, 1691, 2096, 2559, 3022, 3485, 3949):
            second[frame * 4] ^= 0x80
    return first, bytes(second)


def intro_pair() -> tuple[bytes, bytes]:
    rng = random.Random(23)
    first = rng.randbytes(800 * 4) * 4 + rng.randbytes(14800 * 4)
    second = bytearray(rng.randbytes(47 * 4) + first)
    second[(47 + 4000) * 4] ^= 1
    return first, bytes(second)


def analyze(first: bytes, second: bytes) -> OffsetAnalysis:
    return detect_offset(
        len(first) // 4,
        len(second) // 4,
        lambda start, count: first[start * 4 : (start + count) * 4],
        lambda start, count: second[start * 4 : (start + count) * 4],
        CompareOptions(),
        CancellationToken(),
    )


@pytest.mark.parametrize("damaged", [False, True])
def test_damaged_periodic_audio_cannot_hide_near_matching_offsets(
    damaged: bool,
) -> None:
    first, second = periodic_pair(damaged=damaged)
    for a, b in ((first, second), (second, first)):
        result = analyze(a, b)
        assert result.status == OffsetStatus.INCONCLUSIVE
        assert result.frames is None
        assert result.candidates > 1


def test_unique_audio_after_repeated_intro_distinguishes_the_offset() -> None:
    first, second = intro_pair()
    for a, b, expected in ((first, second, 47), (second, first, -47)):
        result = analyze(a, b)
        assert result.status == OffsetStatus.FOUND
        assert result.frames == expected
        assert result.supporting_anchors >= 2
        assert result.candidates > 1


@pytest.mark.parametrize("scenario", ["periodic", "intro"])
@pytest.mark.parametrize(
    "extensions", [("wav", "wav"), ("wav", "flac"), ("flac", "wav"), ("flac", "flac")]
)
def test_repetitive_audio_through_files_in_both_orders(
    tmp_path: Path,
    scenario: str,
    extensions: tuple[str, str],
) -> None:
    first, second = (
        periodic_pair(damaged=True) if scenario == "periodic" else intro_pair()
    )
    a, b = tmp_path / f"a.{extensions[0]}", tmp_path / f"b.{extensions[1]}"
    write_audio(a, first)
    write_audio(b, second)
    before = [hashlib.sha256(path.read_bytes()).digest() for path in (a, b)]
    for left, right, sign in ((a, b, 1), (b, a, -1)):
        result = compare_files(left, right, CompareOptions(), CancellationToken())
        assert not result.exact.identical
        if scenario == "periodic":
            assert result.offset.status == OffsetStatus.INCONCLUSIVE
            assert result.aligned is None
        else:
            assert result.offset.frames == 47 * sign
            assert result.aligned is not None
            assert result.aligned.compared_frames == 18000
            assert result.aligned.mismatched_frames == 1
            assert (
                result.aligned.first_unmatched + result.aligned.second_unmatched == 47
            )
    assert before == [hashlib.sha256(path.read_bytes()).digest() for path in (a, b)]


@pytest.mark.parametrize("size", [16, 31, 64, 294])
@pytest.mark.parametrize("alphabet", [1, 2, 17, 100000])
def test_parallel_scores_match_an_independent_scalar_oracle(
    size: int, alphabet: int
) -> None:
    rng = random.Random(102 + size + alphabet)
    anchor = [rng.randrange(alphabet) for _ in range(size)]
    window = [rng.randrange(alphabet) for _ in range(size + 101)]
    window[13 : 13 + size] = anchor
    window[13 + size // 2] ^= 1
    packed_anchor = b"".join(word.to_bytes(4, "little") for word in anchor)
    packed_window = b"".join(word.to_bytes(4, "little") for word in window)
    scores = score_anchor(packed_anchor, packed_window, CancellationToken())
    assert scores.placements == 102
    for start in range(scores.placements):
        count = sum(
            a == b for a, b in zip(anchor, window[start : start + size], strict=True)
        )
        assert bool(scores.plausible & (1 << start)) == (count * 2 >= size)
        assert bool(scores.strong & (1 << start)) == (count * 10 >= size * 9)
    for direction in (-1, 1):
        evidence = positioned_evidence(
            scores,
            position=111,
            window_start=60,
            direction=direction,
            limit=200,
        )
        for shift in range(-200, 201):
            start = 111 + direction * shift - 60
            eligible = 0 <= start < scores.placements
            bit = 1 << (shift + 200)
            assert bool(evidence.eligible & bit) == eligible
            assert bool(evidence.plausible & bit) == (
                eligible and bool(scores.plausible & (1 << start))
            )
            assert bool(evidence.strong & bit) == (
                eligible and bool(scores.strong & (1 << start))
            )


def test_repetitive_window_scoring_is_cancellable() -> None:
    cancel = CancellationToken()
    cancel.cancel()
    with pytest.raises(JobCancelled):
        score_anchor(bytes(294 * 4), bytes(88294 * 4), cancel)


def test_unavailable_edges_cannot_disprove_a_repeated_alternative() -> None:
    rng = random.Random(12)
    phrase = rng.randbytes(4000 * 4)
    first = phrase * 5
    second = rng.randbytes(2200 * 4) + first
    assert analyze(first, second).status == OffsetStatus.INCONCLUSIVE
    assert analyze(second, first).status == OffsetStatus.INCONCLUSIVE
