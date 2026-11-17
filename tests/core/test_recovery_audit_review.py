"""Repeated reference passages must not duplicate an original's evidence."""

import random
from array import array

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.secure import placement
from openaudiocopy.core.extraction.secure.alignment import Anchor, align_read
from openaudiocopy.core.extraction.secure.checks import check_recovery
from openaudiocopy.core.extraction.secure.fragments import (
    UNKNOWN,
    PairMapping,
    WordRead,
)
from openaudiocopy.core.extraction.secure.mapping import combine_mappings
from openaudiocopy.core.extraction.secure.start_alignment import word_read
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
)


def observations(
    first: int,
    prefix_words: int,
    unique_edges: bool,
) -> tuple[bytes, list[ReadBlock], SampleRange]:
    words = 5200
    second = 2400
    length = 512
    body = 240
    width = 16
    passage = random.Random(290180).randbytes(length * 2)
    pcm = bytearray(random.Random(290179).randbytes(words * 2))
    pcm[first * 2 : (first + length) * 2] = passage
    pcm[second * 2 : (second + length) * 2] = passage
    pcm[(second + body) * 2 : (second + body + width) * 2] = random.Random(
        290181
    ).randbytes(width * 2)
    if unique_edges:
        # Unique left/right anchors do not make their intervening shared words
        # two separate observations. The far packet contains only one interior.
        pcm[(first + 448) * 2 : (first + length) * 2] = random.Random(290220).randbytes(
            64 * 2
        )
        pcm[second * 2 : (second + 64) * 2] = random.Random(290221).randbytes(64 * 2)
        pcm[(second + 448) * 2 : (second + length) * 2] = random.Random(
            290222
        ).randbytes(64 * 2)
        passage = passage[: 448 * 2] + pcm[(second + 448) * 2 : (second + length) * 2]
    truth = bytes(pcm)
    blocks = []
    for index in range(9):
        masks = bytearray(words // 2)
        if index >= 5:
            for position in (first + body, second + body):
                masks[position // 2 : (position + width) // 2] = bytes([15]) * (
                    width // 2
                )
        blocks.append(
            ReadBlock(
                "reference-repetition",
                SectorAddress(0),
                truth,
                index + 1,
                True,
                bytes(masks),
            )
        )
    for index in range(7):
        prefix = random.Random(290198 + index).randbytes((prefix_words + index * 2) * 2)
        suffix = random.Random(290210 + index).randbytes(2500 * 2)
        packet = prefix + passage + suffix
        blocks.append(
            ReadBlock(
                "reference-repetition",
                SectorAddress(0),
                packet,
                index + 10,
                True,
                bytes(len(packet) // 4),
            )
        )
    return (
        truth,
        blocks,
        SampleRange(SampleFramePosition(588), SampleFramePosition(words // 2)),
    )


@pytest.mark.parametrize("shuffle", [0, 29])
@pytest.mark.parametrize(
    ("first", "prefix_words", "unique_edges"),
    [
        (1400, 5000, False),
        (300, 5000, False),
        (1400, 1400, False),
        (1400, 5000, True),
    ],
    ids=[
        "far-repeated-key",
        "repeat-before-reference-crop",
        "near-repeated-key",
        "unique-seeds-shared-original-interior",
    ],
)
def test_one_original_passage_cannot_vote_at_two_reference_occurrences(
    first: int,
    prefix_words: int,
    unique_edges: bool,
    shuffle: int,
) -> None:
    pcm, blocks, wanted = observations(first, prefix_words, unique_edges)
    random.Random(shuffle).shuffle(blocks)
    before = tuple(blocks)
    anchor = Anchor(SampleFramePosition(0), pcm[: 588 * 4])
    token = CancellationToken()
    candidates = [
        candidate
        for block in blocks
        if (candidate := align_read(block, wanted, anchor, 588, token)) is not None
    ]
    result = check_recovery(
        blocks, candidates, wanted, anchor, token, inherited_reads=len(blocks)
    )
    assert tuple(blocks) == before
    for part in result.agreement.confirmed:
        start = wanted.start + part.start
        assert part.pcm == pcm[start * 4 : (start + part.frames) * 4]

    located = {}
    originals = {block.acquisition_id: block for block in blocks}
    for span in result.sources:
        assert len({source.acquisition_id for source in span.observations}) >= 6
        for source in span.observations:
            block = originals[source.acquisition_id]
            begin = source.word_offset * 2
            assert (
                block.pcm[begin : begin + span.source.frames * 4]
                == pcm[span.source.start * 4 : span.source.end * 4]
            )
            for word in range(span.source.frames * 2):
                identity = (source.acquisition_id, source.word_offset + word)
                absolute = span.source.start * 2 + word
                assert identity not in located or located[identity] == absolute
                located[identity] = absolute


@pytest.mark.parametrize(
    "overlap", ["known-known", "known-inserted", "inserted-inserted"]
)
def test_mapping_union_cannot_assign_one_original_word_to_multiple_output_slots(
    overlap: str,
) -> None:
    left = PairMapping(array("i", [UNKNOWN]) * 128, {}, 0)
    right = PairMapping(array("i", [UNKNOWN]) * 128, {}, 0)
    if overlap == "inserted-inserted":
        left.insertions[32] = (100, 32)
        right.insertions[64] = (120, 32)
    else:
        left.positions[:32] = array("i", range(100, 132))
        if overlap == "known-known":
            right.positions[64:96] = array("i", range(100, 132))
        else:
            right.insertions[64] = (120, 16)
    before = (
        array("i", left.positions),
        dict(left.insertions),
        array("i", right.positions),
        dict(right.insertions),
    )
    assert combine_mappings(left, right, CancellationToken(), source_words=256) is None
    assert (
        left.positions,
        left.insertions,
        right.positions,
        right.insertions,
    ) == before


def test_reversed_but_distinct_original_islands_are_not_duplicate_evidence() -> None:
    left = PairMapping(array("i", [UNKNOWN]) * 128, {}, 0)
    right = PairMapping(array("i", [UNKNOWN]) * 128, {}, 0)
    left.positions[:32] = array("i", range(200, 232))
    right.positions[64:96] = array("i", range(100, 132))
    merged = combine_mappings(left, right, CancellationToken(), source_words=256)
    assert merged is not None
    assert merged.positions[:32] == left.positions[:32]
    assert merged.positions[64:96] == right.positions[64:96]


def test_identical_insertion_at_same_boundary_is_one_output_slot() -> None:
    left = PairMapping(array("i", [UNKNOWN]) * 128, {32: (100, 32)}, 1)
    right = PairMapping(array("i", [UNKNOWN]) * 128, {32: (100, 32)}, 1)
    merged = combine_mappings(left, right, CancellationToken(), source_words=256)
    assert merged is not None
    assert merged.insertions == {32: (100, 32)}


def test_retained_key_does_not_suppress_an_independent_fragment_search(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pcm = random.Random(719).randbytes(256)
    block = ReadBlock("seed-refinement", SectorAddress(0), pcm, 1, True)
    view = word_read(block, 0)
    reference = placement.ReferenceRead(block, view, 0)
    existing = PairMapping(array("i", [UNKNOWN]) * 128, {}, 0)
    existing.positions[:32] = array("i", range(32))
    existing.positions[64:96] = array("i", range(64, 96))
    before = array("i", existing.positions)
    searched = []

    def mapped(
        reference: WordRead,
        observed: WordRead,
        index: int,
        position: int,
        cancel: CancellationToken,
    ) -> PairMapping:
        # Independent searches can reach different surviving pieces. Existing
        # coordinates constrain them, but do not replace either search.
        searched.append(index)
        result = PairMapping(array("i", [UNKNOWN]) * 128, {}, 0)
        first, last = (0, 40) if index == 0 else (64, 128)
        result.positions[first:last] = array("i", range(first, last))
        return result

    monkeypatch.setattr(placement, "map_from_fragment", mapped)
    result = placement.refine_read(
        block,
        reference,
        ((0, pcm[:64]), (64, pcm[128:192])),
        CancellationToken(),
        existing=existing,
    )
    assert searched == [0, 64]
    assert result.mapping is not None
    assert result.mapping.positions[96:] == array("i", range(96, 128))
    assert existing.positions == before
