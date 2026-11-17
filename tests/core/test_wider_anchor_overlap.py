"""Wider overlap explains displaced originals without silencing real rivals."""

import random
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.secure.alignment import Anchor, align_read
from openaudiocopy.core.extraction.secure.anchor_evidence import competing_anchor_reads
from openaudiocopy.core.extraction.secure.checks import check_recovery
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
)

PCM = random.Random(76439).randbytes(40 * 2352)
ANCHOR = Anchor(SampleFramePosition(10 * 588), PCM[10 * 2352 : 11 * 2352])
WANTED = SampleRange(SampleFramePosition(11 * 588), SampleFramePosition(16 * 588))


def originals(shift_words: int, *, wider_context: bool = False) -> list[ReadBlock]:
    blocks = []
    for identity in range(1, 17):
        start = 9 + identity % 2
        if wider_context and identity <= 10:
            start -= 4
        shift = shift_words if identity > 10 else 0
        first = start * 2352 + shift * 2
        blocks.append(
            ReadBlock(
                media_id="wider-anchor-overlap",
                start=SectorAddress(start),
                pcm=PCM[first : first + (14 if wider_context else 10) * 2352],
                acquisition_id=identity,
                fresh=True,
            )
        )
    return blocks


@pytest.mark.parametrize("shift", (-3603, -3602, 2386, 2387))
@pytest.mark.parametrize("inherited", (False, True))
@pytest.mark.parametrize("shuffle", (0, 93))
def test_wider_overlap_uses_original_samples_in_live_and_retained_comparisons(
    shift: int, inherited: bool, shuffle: int
) -> None:
    blocks = originals(shift, wider_context=True)
    random.Random(shuffle).shuffle(blocks)
    before = tuple(blocks)
    token = CancellationToken()
    candidates = [
        placed
        for block in blocks
        if (placed := align_read(block, WANTED, ANCHOR, 588, token)) is not None
    ]
    result = check_recovery(
        blocks,
        candidates,
        WANTED,
        ANCHOR,
        token,
        inherited_reads=len(blocks) if inherited else 0,
    )

    assert result.agreement.pcm == PCM[WANTED.start * 4 : WANTED.end * 4]
    assert not result.anchor_conflict
    assert not result.agreement.unresolved
    assert tuple(blocks) == before
    by_id = {block.acquisition_id: block for block in blocks}
    represented = set()
    for span in result.sources:
        for observation in span.observations:
            block = by_id[observation.acquisition_id]
            first = observation.word_offset * 2
            assert (
                block.pcm[first : first + span.source.frames * 4]
                == PCM[span.source.start * 4 : span.source.end * 4]
            )
            represented.add(observation.acquisition_id)
    assert represented == set(range(1, 17))


@pytest.mark.parametrize("shift", (-3602, 2386))
@pytest.mark.parametrize(
    "fault",
    (
        "changed_interior",
        "flagged_interior",
        "repeated_anchor",
        "flagged_repeat",
        "nonfresh_donors",
        "duplicate_donors",
        "missing_identity",
        "five_donors",
        "tied_donors",
    ),
)
def test_unexplained_competitor_still_challenges_anchor(shift: int, fault: str) -> None:
    blocks = originals(shift, wider_context=True)
    if fault in ("changed_interior", "flagged_interior"):
        # Outside both the nominal passage and any shifted anchor, but inside
        # the shared overlap. A local key match must not excuse this difference.
        for index in range(10, 16):
            block = blocks[index]
            pcm = bytearray(block.pcm)
            flags = bytearray(len(pcm) // 4)
            if fault == "changed_interior":
                pcm[6 * 2352 + 80] ^= 0x45
            else:
                flags[6 * 588 + 20] = 15
            blocks[index] = replace(block, pcm=bytes(pcm), c2_masks=bytes(flags))
    elif fault in ("repeated_anchor", "flagged_repeat"):
        for index in range(10, 16):
            block = blocks[index]
            pcm = bytearray(block.pcm)
            # For the forward shift this inserts an incompatible anchor; for
            # the backward shift it repeats the one already present.
            pcm[-2352:] = ANCHOR.pcm
            flags = bytearray(len(pcm) // 4)
            if fault == "flagged_repeat":
                flags[-588:] = bytes([15]) * 588
            blocks[index] = replace(block, pcm=bytes(pcm), c2_masks=bytes(flags))
    elif fault == "nonfresh_donors":
        blocks[:5] = [replace(block, fresh=False) for block in blocks[:5]]
    elif fault == "duplicate_donors":
        blocks[:5] = [blocks[5]] * 5
    elif fault == "missing_identity":
        blocks[:5] = [replace(block, acquisition_id=None) for block in blocks[:5]]
    elif fault == "five_donors":
        blocks = blocks[5:]
    elif fault == "tied_donors":
        blocks = blocks[4:]
    assert set(competing_anchor_reads(blocks, ANCHOR, 6, CancellationToken())) == set(
        range(11, 17)
    )


def test_shared_anchor_cannot_explain_an_uncaptured_nominal_passage() -> None:
    blocks = originals(-3602)
    assert set(competing_anchor_reads(blocks, ANCHOR, 6, CancellationToken())) == set(
        range(11, 17)
    )


def test_disagreeing_donor_translation_keeps_competitor() -> None:
    blocks = originals(2386)
    # One donor has its nominal anchor replaced and the actual full anchor
    # occurs a few words later. It proposes a different packet translation.
    block = blocks[0]
    first = (ANCHOR.start - block.start * 588) * 4
    pcm = bytearray(block.pcm)
    pcm[first : first + 20] = bytes(20)
    pcm[first + 20 : first + 20 + len(ANCHOR.pcm)] = ANCHOR.pcm
    blocks[0] = replace(block, pcm=bytes(pcm))

    assert set(competing_anchor_reads(blocks, ANCHOR, 6, CancellationToken())) == set(
        range(11, 17)
    )


def test_cancellation_inside_wider_search_preserves_originals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openaudiocopy.core.extraction.secure import anchor_evidence

    blocks = originals(2386)
    before = tuple(blocks)
    token = CancellationToken()
    search = anchor_evidence.find_word_fragment
    calls = 0

    def interrupt(pcm: bytes, key: bytes, cancel: CancellationToken) -> int | None:
        nonlocal calls
        calls += 1
        if calls == 15:
            token.cancel()
        return search(pcm, key, cancel)

    monkeypatch.setattr(anchor_evidence, "find_word_fragment", interrupt)
    with pytest.raises(JobCancelled):
        competing_anchor_reads(blocks, ANCHOR, 6, token)
    assert tuple(blocks) == before
    assert calls == 15
