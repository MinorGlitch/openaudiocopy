"""Sparse damage, ambiguity and unknown observations retain the scalar policy."""

import random

import pytest
from agreement_reference import compare_reads as reference

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.extraction.secure import agreement
from openaudiocopy.core.extraction.secure.alignment import Candidate


@pytest.mark.parametrize("frames", [1, 255, 256, 257, 1176, 37632])
@pytest.mark.parametrize("unknown", [0, 7, 16])
def test_chunking_preserves_scalar_votes_and_ranges(frames: int, unknown: int) -> None:
    randomizer = random.Random(19)
    pcm = randomizer.randbytes(frames * 4)
    reads = []
    for index in range(16):
        audio = bytearray(pcm)
        flags = bytearray(frames)
        for _ in range(30):
            at = randomizer.randrange(frames)
            if index % 3:
                audio[at * 4] ^= randomizer.randrange(256)
            else:
                flags[at] = randomizer.randrange(1, 256)
        reads.append(Candidate(bytes(audio), bytes(flags)))

    expected = reference(reads, frames, 6, CancellationToken(), unplaced_reads=unknown)
    actual = agreement.compare_reads(
        reads, frames, 6, CancellationToken(), unplaced_reads=unknown
    )
    assert (actual.pcm, actual.unresolved) == (expected.pcm, expected.unresolved)


@pytest.mark.parametrize("case", ["tie", "flagged", "unknown", "minority"])
def test_unresolved_intervals_merge_across_chunk_edges(case: str) -> None:
    pcm = b"\x01\x02\x03\x04" * 1024
    alternative = pcm[: 252 * 4] + bytes(12 * 4) + pcm[264 * 4 :]
    clean, changed = Candidate(pcm), Candidate(alternative)
    unknown = 0
    if case == "tie":
        reads = [clean] * 8 + [changed] * 8
    elif case == "flagged":
        reads = [Candidate(pcm, bytes(252) + bytes([255]) * 12 + bytes(760))] * 16
    elif case == "unknown":
        reads, unknown = [changed] * 6 + [clean] * 3, 7
    else:
        reads = [changed] + [clean] * 15

    expected = reference(reads, 1024, 6, CancellationToken(), unplaced_reads=unknown)
    actual = agreement.compare_reads(
        reads, 1024, 6, CancellationToken(), unplaced_reads=unknown
    )
    assert (actual.pcm, actual.unresolved) == (expected.pcm, expected.unresolved)


def test_only_damaged_chunk_needs_scalar_voting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    frames = 64 * 588
    pcm = random.Random(88).randbytes(frames * 4)
    flags = bytes(100) + b"\x01" + bytes(frames - 101)
    reads = [Candidate(pcm, flags)] + [Candidate(pcm)] * 15
    voted = []
    original = agreement._vote_frames

    def record(
        candidates: list[Candidate],
        count: int,
        required: int,
        unknown: int,
        order_mask: bytearray,
    ) -> agreement.ReadAgreement:
        voted.append(count)
        return original(
            candidates,
            count,
            required,
            unknown,
            order_mask,
        )

    monkeypatch.setattr(agreement, "_vote_frames", record)
    actual = agreement.compare_reads(reads, frames, 6, CancellationToken())
    assert actual.pcm == pcm and not actual.unresolved
    assert voted == [256]


def test_cancel_between_chunks(monkeypatch: pytest.MonkeyPatch) -> None:
    token = CancellationToken()
    pcm = bytes(1024 * 4)
    reads = [Candidate(pcm, b"\x01" + bytes(1023))] + [Candidate(pcm)] * 15
    original = agreement._vote_frames

    def cancel(
        candidates: list[Candidate],
        frames: int,
        required: int,
        unknown: int,
        order_mask: bytearray,
    ) -> agreement.ReadAgreement:
        result = original(
            candidates,
            frames,
            required,
            unknown,
            order_mask,
        )
        token.cancel()
        return result

    monkeypatch.setattr(agreement, "_vote_frames", cancel)
    with pytest.raises(JobCancelled):
        agreement.compare_reads(reads, 1024, 6, token)
