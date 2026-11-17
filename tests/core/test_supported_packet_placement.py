"""Whole-packet placement uses established coordinates without inventing votes."""

import random
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.secure.alignment import Anchor, align_read
from openaudiocopy.core.extraction.secure.checks import check_recovery
from openaudiocopy.core.extraction.secure.reconstruction import Reconstruction
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
)

WANTED = SampleRange(SampleFramePosition(588), SampleFramePosition(1176))


def _originals(word_shift: int = 0) -> tuple[bytes, list[ReadBlock]]:
    pcm = random.Random(672813).randbytes(1176 * 4)
    blocks = []
    for index in range(9):
        masks = bytes(1176)
        if index >= 5:
            masks = bytes(588) + bytes([15]) * 588
        blocks.append(
            ReadBlock(
                media_id="supported-packet-placement",
                start=SectorAddress(0),
                pcm=pcm,
                acquisition_id=index + 1,
                fresh=True,
                c2_masks=masks,
            )
        )
    for index in range(7):
        # Distinct unrelated prefixes supply neither a common rival passage
        # nor a nominal coordinate. The real audio occurs far beyond jitter.
        prefix = random.Random(91642 + index).randbytes(
            (2352 + index) * 4 + word_shift * 2
        )
        observed = prefix + pcm[: 882 * 4]
        if word_shift % 2:
            observed += b"\x89\xa1"
        blocks.append(
            ReadBlock(
                media_id="supported-packet-placement",
                start=SectorAddress(0),
                pcm=observed,
                acquisition_id=index + 10,
                fresh=True,
                c2_masks=bytes(len(observed) // 4),
            )
        )
    return pcm, blocks


def _assess(pcm: bytes, blocks: list[ReadBlock]) -> Reconstruction:
    token = CancellationToken()
    anchor = Anchor(SampleFramePosition(0), pcm[: 588 * 4])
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
        inherited_reads=len(blocks),
    )


@pytest.mark.parametrize("shuffle_seed", [0, 1, 73, 921])
@pytest.mark.parametrize("word_shift", [0, 1])
def test_supported_coordinates_distinguish_uncontested_tail_from_unknown_phase(
    shuffle_seed: int,
    word_shift: int,
) -> None:
    pcm, blocks = _originals(word_shift)
    random.Random(shuffle_seed).shuffle(blocks)
    before = tuple(blocks)
    result = _assess(pcm, blocks)

    assert tuple(blocks) == before
    assert not result.anchor_conflict
    end = 882 if word_shift else 1176
    if word_shift:
        # The opposite channel phase leaves unknown tail positions, which
        # cannot be excluded like the established packet ends in the even case.
        assert result.agreement.pcm is None
        assert result.agreement.unresolved == (
            SampleRange(SampleFramePosition(294), SampleFramePosition(588)),
        )
    else:
        assert result.agreement.pcm == pcm[588 * 4 :]
        assert not result.agreement.unresolved
    assert len(result.agreement.confirmed) == 1
    part = result.agreement.confirmed[0]
    assert part.start == 0
    assert part.pcm == pcm[588 * 4 : end * 4]

    originals = {block.acquisition_id: block for block in blocks}
    covered = set()
    for span in result.sources:
        supporters = {item.acquisition_id for item in span.observations}
        if span.source.start < 882:
            assert span.source.end <= 882
            assert supporters == {1, 2, 3, 4, 5, 10, 11, 12, 13, 14, 15, 16}
        else:
            assert supporters == {1, 2, 3, 4, 5}
        for item in span.observations:
            block = originals[item.acquisition_id]
            expected_word = span.source.start * 2
            if item.acquisition_id >= 10:
                expected_word += (2352 + item.acquisition_id - 10) * 2
                expected_word += word_shift
            assert item.word_offset == expected_word
            assert (
                block.pcm[
                    item.word_offset * 2 : item.word_offset * 2 + span.source.frames * 4
                ]
                == pcm[span.source.start * 4 : span.source.end * 4]
            )
            assert block.c2_masks is not None
            assert not any(
                block.c2_masks[
                    item.word_offset // 2 : item.word_offset // 2 + span.source.frames
                ]
            )
        covered.update(range(span.source.start, span.source.end))
    assert covered == set(range(588, end))


def test_a_far_repeated_passage_cannot_choose_its_own_position() -> None:
    pcm, blocks = _originals()
    for index in range(9, 16):
        block = blocks[index]
        repeated = block.pcm + pcm[: 882 * 4]
        blocks[index] = replace(block, pcm=repeated, c2_masks=bytes(len(repeated) // 4))

    result = _assess(pcm, blocks)

    assert not result.agreement.confirmed
    assert result.agreement.pcm is None


def test_c2_obscured_far_keys_cannot_supply_positions() -> None:
    pcm, blocks = _originals()
    for index in range(9, 16):
        block = blocks[index]
        first = 2352 + index - 9
        flags = bytearray(len(block.pcm) // 4)
        flags[first : first + 588] = bytes([15]) * 588
        blocks[index] = replace(block, c2_masks=bytes(flags))

    result = _assess(pcm, blocks)

    assert not result.agreement.confirmed
    assert result.agreement.pcm is None


def test_five_coordinate_supporters_cannot_bootstrap_far_packet_votes() -> None:
    pcm, blocks = _originals()
    for index in range(5, 9):
        blocks[index] = replace(blocks[index], c2_masks=bytes([15]) * 1176)

    result = _assess(pcm, blocks)

    assert not result.agreement.confirmed
    assert result.agreement.pcm is None


def test_coherent_competing_anchor_still_refuses_far_packet_recovery() -> None:
    pcm, blocks = _originals()
    rival = random.Random(49273).randbytes(2352 * 4)
    for index in range(9, 16):
        changed = rival + pcm[: 882 * 4]
        blocks[index] = replace(
            blocks[index], pcm=changed, c2_masks=bytes(len(changed) // 4)
        )

    result = _assess(pcm, blocks)

    assert result.anchor_conflict
    assert not result.agreement.confirmed
    assert result.agreement.ordering_conflicts == (
        SampleRange(SampleFramePosition(0), SampleFramePosition(588)),
    )
