"""An anchor inside the request must not discard its already located beginning."""

import random
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.secure.alignment import Anchor, align_read
from openaudiocopy.core.extraction.secure.checks import check_recovery
from openaudiocopy.core.extraction.secure.reconstruction import Reconstruction
from openaudiocopy.core.extraction.secure.start_alignment import align_starts
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
)

PCM = random.Random(81613).randbytes(24 * 2352)
WANTED = SampleRange(SampleFramePosition(10 * 588), SampleFramePosition(11 * 588))
EXPECTED = PCM[WANTED.start * 4 : WANTED.end * 4]
ANCHOR = Anchor(WANTED.start, EXPECTED)


def originals(shift: int, *, flagged: bool = False) -> list[ReadBlock]:
    result = []
    for index in range(19):
        start = 8 - index % 3
        actual = start * 588 + (shift if index >= 3 else 0)
        pcm = bytearray(PCM[actual * 4 : (actual + 6 * 588) * 4])
        flags = bytearray(len(pcm) // 4)
        if index >= 3:
            # Different originals lose different words in the first16 frames.
            # No32-word prefix admits the required majority, but the unchanged
            # shorter start keys can still locate these independent originals.
            frame = WANTED.start + index - 3 - actual
            pcm[frame * 4] ^= 0x55
            if flagged:
                flags[frame] = 0xF
        result.append(
            ReadBlock(
                "overlapping-anchor",
                SectorAddress(start),
                bytes(pcm),
                index + 1,
                True,
                bytes(flags) if flagged else None,
            )
        )
    return result


def assess(blocks: list[ReadBlock], anchor: Anchor = ANCHOR) -> Reconstruction:
    token = CancellationToken()
    candidates = [
        candidate
        for block in blocks
        if (candidate := align_read(block, WANTED, anchor, 588, token)) is not None
    ]
    return check_recovery(
        blocks,
        candidates,
        WANTED,
        anchor,
        token,
        align_reads=True,
        inherited_reads=len(blocks),
    )


@pytest.mark.parametrize("shift", (-588, -17, 0, 23, 588))
@pytest.mark.parametrize("flagged", (False, True))
def test_damaged_prefix_keeps_known_start_without_inventing_original_positions(
    shift: int,
    flagged: bool,
) -> None:
    blocks = originals(shift, flagged=flagged)
    result = assess(blocks)

    assert result.agreement.pcm == EXPECTED
    assert result.sources
    by_id = {block.acquisition_id: block for block in blocks}
    for span in result.sources:
        selected = PCM[span.source.start * 4 : span.source.end * 4]
        assert len({item.acquisition_id for item in span.observations}) >= 6
        for source in span.observations:
            block = by_id[source.acquisition_id]
            first = source.word_offset * 2
            assert block.pcm[first : first + len(selected)] == selected
            if block.c2_masks is not None:
                first_frame = first // 4
                last_frame = (first + len(selected) + 3) // 4
                assert not any(block.c2_masks[first_frame:last_frame])


def test_matching_anchor_is_not_an_extra_value_vote() -> None:
    blocks = originals(23)
    wrong = bytearray(EXPECTED)
    wrong[200 * 4] ^= 0x55
    anchor = Anchor(WANTED.start, bytes(wrong))
    for index in range(3):
        block = blocks[index]
        pcm = bytearray(block.pcm)
        pcm[(WANTED.start + 200 - block.start * 588) * 4] ^= 0x55
        blocks[index] = replace(block, pcm=bytes(pcm))

    result = assess(blocks, anchor)

    for portion in result.agreement.confirmed:
        assert (
            portion.pcm
            == EXPECTED[portion.start * 4 : (portion.start + portion.frames) * 4]
        )
    for span in result.sources:
        assert len({item.acquisition_id for item in span.observations}) >= 6


def test_short_prefix_still_needs_unique_clean_placement_and_majority() -> None:
    repeated = b"\x12\x34\x56\x78" * (6 * 588)
    blocks = [
        ReadBlock("periodic", SectorAddress(8), repeated, index + 1, True)
        for index in range(19)
    ]
    anchor = Anchor(WANTED.start, repeated[:2352])
    result = align_starts(
        blocks, WANTED, anchor, 6, CancellationToken(), nominal_reads_from=len(blocks)
    )
    assert result is None


def test_overlapping_anchor_search_remains_cancellable() -> None:
    token = CancellationToken()
    token.cancel()
    with pytest.raises(JobCancelled):
        align_starts(originals(23), WANTED, ANCHOR, 6, token)


@pytest.mark.parametrize("placed", (5, 6, 9, 10))
def test_overlapping_anchor_keeps_every_unplaced_original_in_the_threshold(
    placed: int,
) -> None:
    rng = random.Random(91826)
    blocks = originals(0)
    for index, block in enumerate(blocks):
        if index < placed:
            first = block.start * 2352
            pcm = PCM[first : first + len(block.pcm)]
        else:
            pcm = rng.randbytes(len(block.pcm))
        blocks[index] = replace(block, pcm=pcm)

    result = assess(blocks)

    if placed == 10:
        assert result.agreement.pcm == EXPECTED
    else:
        assert result.agreement.pcm is None
        assert not result.agreement.confirmed


def test_unrelated_anchor_cannot_supply_a_coordinate_or_a_value() -> None:
    blocks = originals(0)
    for index, block in enumerate(blocks):
        first = block.start * 2352
        blocks[index] = replace(block, pcm=PCM[first : first + len(block.pcm)])
    anchor = Anchor(WANTED.start, PCM[20 * 2352 : 21 * 2352])

    result = assess(blocks, anchor)

    assert result.agreement.pcm is None
    assert not result.agreement.confirmed


@pytest.mark.parametrize("later", [20, 64, 572])
@pytest.mark.parametrize("shift_prefix", [False, True])
def test_anchor_starting_later_does_not_establish_an_earlier_start_key(
    later: int, shift_prefix: bool
) -> None:
    blocks = originals(0)
    for index, block in enumerate(blocks):
        first = block.start * 2352
        data = bytearray(PCM[first : first + len(block.pcm)])
        if shift_prefix:
            beginning = (WANTED.start - block.start * 588) * 4
            end = beginning + later * 4
            # A correlated odd-word omission/repetition changes only the
            # unanchored prefix and restores the original offset before it.
            data[beginning:end] = data[beginning + 2 : end] + data[end - 2 : end]
        blocks[index] = replace(block, pcm=bytes(data))
    anchor = Anchor(SampleFramePosition(WANTED.start + later), EXPECTED[later * 4 :])

    placed = align_starts(
        blocks, WANTED, anchor, 6, CancellationToken(), nominal_reads_from=len(blocks)
    )

    assert placed is not None
    assert placed.wanted_word == -later * 2
    result = assess(blocks, anchor)
    assert result.agreement.pcm is None
    assert result.agreement.unresolved == (
        SampleRange(SampleFramePosition(0), SampleFramePosition(later)),
    )
    assert len(result.agreement.confirmed) == 1
    suffix = result.agreement.confirmed[0]
    assert suffix.start == later
    assert suffix.pcm == EXPECTED[later * 4 :]
    originals_by_id = {block.acquisition_id: block for block in blocks}
    for span in result.sources:
        assert span.source.start >= WANTED.start + later
        expected = PCM[span.source.start * 4 : span.source.end * 4]
        assert len(span.observations) >= 10
        for source in span.observations:
            original = originals_by_id[source.acquisition_id]
            first = source.word_offset * 2
            assert original.pcm[first : first + len(expected)] == expected


@pytest.mark.parametrize("shift", [-17, 23])
def test_late_anchor_preserves_shifted_original_suffix_coordinates(shift: int) -> None:
    anchor = Anchor(SampleFramePosition(WANTED.start + 20), EXPECTED[20 * 4 :])
    blocks = originals(shift)
    result = assess(blocks, anchor)

    assert result.agreement.pcm is None
    assert result.agreement.unresolved == (
        SampleRange(SampleFramePosition(0), SampleFramePosition(20)),
    )
    assert result.agreement.confirmed[0].pcm == EXPECTED[20 * 4 :]
    by_id = {block.acquisition_id: block for block in blocks}
    for span in result.sources:
        expected = PCM[span.source.start * 4 : span.source.end * 4]
        for source in span.observations:
            original = by_id[source.acquisition_id]
            first = source.word_offset * 2
            assert original.pcm[first : first + len(expected)] == expected


def test_anchor_beyond_request_cannot_order_earlier_inherited_words() -> None:
    start = SampleFramePosition(WANTED.end + 200)
    anchor = Anchor(start, PCM[start * 4 : (start + 128) * 4])

    result = assess(originals(0), anchor)

    assert result.agreement.pcm is None
    assert not result.agreement.confirmed
    assert result.agreement.unresolved == (
        SampleRange(SampleFramePosition(0), SampleFramePosition(WANTED.frames)),
    )
