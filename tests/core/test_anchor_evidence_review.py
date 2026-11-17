"""Independent adversarial checks for corroborated competing anchor evidence."""

import random
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.saved_audio import PreviousRead
from openaudiocopy.core.extraction.secure.agreement import ReadAgreement
from openaudiocopy.core.extraction.secure.alignment import Anchor, align_read
from openaudiocopy.core.extraction.secure.anchor_evidence import competing_anchor_reads
from openaudiocopy.core.extraction.secure.checks import check_recovery
from openaudiocopy.core.extraction.secure.fragments import WordRead
from openaudiocopy.core.extraction.secure.overlap import OverlapResult, PreviousOverlap
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
)

FIRST = random.Random(891731).randbytes(1400 * 4)
RIVAL = random.Random(701319).randbytes(1400 * 4)
ANCHOR = Anchor(SampleFramePosition(0), FIRST[: 588 * 4])
WANTED = SampleRange(SampleFramePosition(588), SampleFramePosition(1176))


def original(identity: int, pcm: bytes, flags: bytes | None = None) -> ReadBlock:
    return ReadBlock("anchor-review", SectorAddress(0), pcm, identity, True, flags)


def originals(rivals: int = 6) -> list[ReadBlock]:
    return [original(i + 1, FIRST) for i in range(7)] + [
        original(i + 8, RIVAL) for i in range(rivals)
    ]


def assess(blocks: list[ReadBlock], *, aligned: bool, inherited: bool) -> ReadAgreement:
    token = CancellationToken()
    candidates = [
        item
        for block in blocks
        if (item := align_read(block, WANTED, ANCHOR if aligned else None, 588, token))
        is not None
    ]
    return check_recovery(
        blocks,
        candidates,
        WANTED,
        ANCHOR,
        token,
        align_reads=aligned,
        inherited_reads=len(blocks) if inherited else 0,
    ).agreement


@pytest.mark.parametrize("seed", [0, 1, 19])
@pytest.mark.parametrize("inherited", [False, True])
def test_coherent_competitor_blocks_anchor_without_choosing_a_minority(
    seed: int,
    inherited: bool,
) -> None:
    blocks = originals()
    random.Random(seed).shuffle(blocks)
    before = tuple(blocks)
    result = assess(blocks, aligned=True, inherited=inherited)
    assert result.pcm is None
    assert not result.confirmed
    assert result.ordering_conflicts == (
        SampleRange(SampleFramePosition(0), SampleFramePosition(588)),
    )
    assert tuple(blocks) == before


def test_duplicate_and_nonfresh_originals_do_not_manufacture_a_cohort() -> None:
    blocks = originals(5)
    blocks.extend([blocks[-1], blocks[-1]])
    blocks.append(replace(original(100, RIVAL), fresh=False))
    assert competing_anchor_reads(blocks, ANCHOR, 6, CancellationToken()) == ()
    blocks.append(original(101, RIVAL))
    found = competing_anchor_reads(blocks, ANCHOR, 6, CancellationToken())
    assert set(found) == {8, 9, 10, 11, 12, 101}


@pytest.mark.parametrize("frames", [0, 1, 2, 3])
def test_anchor_without_an_existing_locator_key_cannot_support_a_challenge(
    frames: int,
) -> None:
    anchor = Anchor(SampleFramePosition(0), ANCHOR.pcm[: frames * 4])
    assert competing_anchor_reads(originals(), anchor, 6, CancellationToken()) == ()


def test_c2_obscured_competing_overlap_is_not_clean_positional_evidence() -> None:
    blocks = originals()
    mask = bytearray(len(RIVAL) // 4)
    mask[81] = 1
    blocks[7:] = [replace(block, c2_masks=bytes(mask)) for block in blocks[7:]]
    assert competing_anchor_reads(blocks, ANCHOR, 6, CancellationToken()) == ()
    assert assess(blocks, aligned=True, inherited=True).pcm == FIRST[588 * 4 : 1176 * 4]


def test_odd_word_jitter_is_placed_before_looking_for_rivals() -> None:
    blocks = [original(i + 1, FIRST[(i % 4) * 2 :]) for i in range(13)]
    assert competing_anchor_reads(blocks, ANCHOR, 6, CancellationToken()) == ()
    assert assess(blocks, aligned=True, inherited=True).pcm == FIRST[588 * 4 : 1176 * 4]


@pytest.mark.parametrize("pattern", [bytes(4), bytes.fromhex("0100020003000400")])
def test_repeated_overlap_has_no_unique_original_to_original_location(
    pattern: bytes,
) -> None:
    repeated = pattern * (len(RIVAL) // len(pattern))
    blocks = originals(0) + [original(i + 8, repeated) for i in range(6)]
    assert competing_anchor_reads(blocks, ANCHOR, 6, CancellationToken()) == ()


def test_nominal_mode_independent_of_anchor_is_not_vetoed_by_anchor_alone() -> None:
    # No unique displaced overlap exists. The ordinary requested-position voter
    # remains responsible for this result, rather than consulting a wrong anchor.
    blocks = [original(i + 1, RIVAL) for i in range(13)]
    result = assess(blocks, aligned=False, inherited=False)
    assert result.pcm == RIVAL[588 * 4 : 1176 * 4]


def test_later_coherent_majority_reopens_an_old_tail_before_alignment_filtering() -> (
    None
):
    previous = PreviousRead(
        source=SampleRange(SampleFramePosition(0), SampleFramePosition(588)),
        pcm=ANCHOR.pcm,
        attempts=7,
        observations=tuple(originals(0)),
        completed_read_count=7,
    )
    overlap = PreviousOverlap(previous)
    for index in range(8):
        overlap.received(original(100 + index, RIVAL), collected=True)
    assert overlap.check(CancellationToken()) is OverlapResult.CONFLICTING
    assert overlap.ordering_conflicts == (previous.source,)
    assert len(overlap.previous.observations) == 15
    assert overlap.previous.pcm == ANCHOR.pcm


def test_cancelled_challenge_does_not_mutate_observations() -> None:
    blocks = originals()
    before = tuple(blocks)
    token = CancellationToken()
    token.cancel()
    with pytest.raises(JobCancelled):
        competing_anchor_reads(blocks, ANCHOR, 6, token)
    assert tuple(blocks) == before


@pytest.mark.parametrize("period_frames", [2, 4, 8, 16])
def test_clipped_periodic_packet_does_not_gain_identity_from_its_length(
    period_frames: int,
) -> None:
    pattern = random.Random(9123).randbytes(period_frames * 4)
    pcm = (pattern * (588 // period_frames + 1))[: 588 * 4]
    blocks = originals(0) + [original(i + 8, pcm) for i in range(6)]
    assert competing_anchor_reads(blocks, ANCHOR, 6, CancellationToken()) == ()


def test_nonrepeating_packet_exactly_as_long_as_overlap_can_challenge() -> None:
    blocks = originals(0) + [original(i + 8, RIVAL[: 588 * 4]) for i in range(6)]
    assert set(competing_anchor_reads(blocks, ANCHOR, 6, CancellationToken())) == set(
        range(8, 14)
    )


def test_cancellation_during_fragment_search_preserves_all_originals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openaudiocopy.core.extraction.secure import anchor_evidence

    blocks = originals()
    before = tuple(blocks)
    token = CancellationToken()
    calls = 0
    locate = anchor_evidence.locate_word_fragment

    def interrupted(
        read: WordRead, key: bytes, nominal: int, cancel: CancellationToken
    ) -> int | None:
        nonlocal calls
        calls += 1
        if calls == 7:
            token.cancel()
        return locate(read, key, nominal, cancel)

    monkeypatch.setattr(anchor_evidence, "locate_word_fragment", interrupted)
    with pytest.raises(JobCancelled):
        competing_anchor_reads(blocks, ANCHOR, 6, token)
    assert calls == 7
    assert tuple(blocks) == before


@pytest.mark.parametrize("ambiguous_first", [False, True])
def test_ambiguous_seed_does_not_suppress_a_later_unique_seed(
    ambiguous_first: bool,
) -> None:
    key = RIVAL[: 588 * 4]
    ambiguous = original(8, key * 2)
    rivals = [original(identity, RIVAL) for identity in range(9, 15)]
    if ambiguous_first:
        rivals.insert(0, ambiguous)
    else:
        rivals.append(ambiguous)
    blocks = originals(0) + rivals
    assert set(competing_anchor_reads(blocks, ANCHOR, 6, CancellationToken())) == set(
        range(9, 15)
    )
