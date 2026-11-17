"""Recover later original fragments without treating unknown positions as votes."""

import random
import struct
from array import array
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.secure import fragments, placement, reconstruction
from openaudiocopy.core.extraction.secure.fragments import (
    UNKNOWN,
    PairMapping,
    WordRead,
    map_read,
)
from openaudiocopy.core.extraction.secure.reconstruction import reconstruct
from openaudiocopy.core.extraction.secure.start_alignment import align_starts
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
)

WORDS = 5880
WANTED = SampleRange(SampleFramePosition(0), SampleFramePosition(2352))
DISPUTED_WORD = 4200


def _reads(*, slip: int = 0) -> tuple[bytes, list[ReadBlock]]:
    rng = random.Random(23572)
    original = struct.pack("<5880H", *(rng.randrange(65536) for _ in range(WORDS)))
    blocks = []

    for index in range(16):
        pcm = bytearray(original)
        if index < 5:
            pcm[DISPUTED_WORD * 2] ^= 0x31
        elif index >= 9:
            for word in range(1000, 2000, 24):
                pcm[word * 2] ^= 0x5B
            if slip < 0:
                pcm = pcm[:5000] + pcm[5002:] + b"\x00\x00"
            elif slip > 0:
                pcm = pcm[:5000] + pcm[5000:5002] + pcm[5000:-2]

        blocks.append(
            ReadBlock(
                media_id="partial-fragments",
                start=SectorAddress(0),
                pcm=bytes(pcm),
                acquisition_id=index + 1,
                fresh=True,
            )
        )

    return original, blocks


@pytest.mark.parametrize("order", ["original", "reverse", "shuffled"])
@pytest.mark.parametrize("cropped", [False, True])
def test_later_fragments_of_start_aligned_reads_can_supply_the_majority(
    order: str,
    cropped: bool,
) -> None:
    original, blocks = _reads()
    if cropped:
        for index in range(1, len(blocks), 2):
            blocks[index] = replace(
                blocks[index],
                start=SectorAddress(-1),
                pcm=original[-2352:] + blocks[index].pcm,
            )
    if order == "reverse":
        blocks.reverse()
    elif order == "shuffled":
        random.Random(448).shuffle(blocks)

    result = reconstruct(blocks, WANTED, None, 6, CancellationToken())

    assert result.agreement.pcm == original[: WANTED.frames * 4]
    assert result.agreement.unresolved == ()
    source_ids = {
        source.acquisition_id for span in result.sources for source in span.observations
    }
    assert source_ids == set(range(1, 17))


@pytest.mark.parametrize("slip", [-1, 1])
def test_later_fragments_preserve_an_omitted_or_repeated_words_order(slip: int) -> None:
    original, blocks = _reads(slip=slip)

    result = reconstruct(blocks, WANTED, None, 6, CancellationToken())

    assert result.agreement.pcm == original[: WANTED.frames * 4]


def test_c2_marked_suffixes_cannot_supply_new_clean_anchors_or_audio() -> None:
    _, blocks = _reads()
    for index in range(9, len(blocks)):
        flags = bytearray(WORDS // 2)
        flags[500:] = b"\x0f" * (len(flags) - 500)
        blocks[index] = replace(blocks[index], c2_masks=bytes(flags))

    result = reconstruct(blocks, WANTED, None, 6, CancellationToken())

    assert result.agreement.pcm is None
    assert any(
        region.start <= DISPUTED_WORD // 2 < region.end
        for region in result.agreement.unresolved
    )


def test_unplaced_acquisitions_remain_in_the_fragment_majority_threshold() -> None:
    _, blocks = _reads()
    blocks.extend(
        replace(
            blocks[0],
            pcm=struct.pack("<H", value) * WORDS,
            acquisition_id=17 + value,
        )
        for value in range(7)
    )

    result = reconstruct(blocks, WANTED, None, 6, CancellationToken())

    assert result.agreement.pcm is None
    assert any(
        region.start <= DISPUTED_WORD // 2 < region.end
        for region in result.agreement.unresolved
    )


@pytest.mark.parametrize("allow_alternative", [False, True])
def test_repeated_suffix_requires_an_unambiguous_original_template(
    allow_alternative: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original, blocks = _reads()
    pattern = original[4800:4832]
    expected = original[:4800] + (pattern * WORDS)[: len(original) - 4800]
    for index, block in enumerate(blocks):
        pcm = bytearray(block.pcm[:4800] + expected[4800:])
        if index < 5:
            pcm[DISPUTED_WORD * 2] ^= 0x31
        blocks[index] = replace(block, pcm=bytes(pcm))

    if not allow_alternative:
        monkeypatch.setattr(
            reconstruction, "rank_alternate_templates", lambda *args: ()
        )

    result = reconstruct(blocks, WANTED, None, 6, CancellationToken())

    if allow_alternative:
        assert result.agreement.pcm == expected[: WANTED.frames * 4]
    else:
        assert result.agreement.pcm is None
        assert any(
            region.start <= DISPUTED_WORD // 2 < region.end
            for region in result.agreement.unresolved
        )
    for portion in result.agreement.confirmed:
        assert (
            portion.pcm
            == expected[portion.start * 4 : (portion.start + portion.frames) * 4]
        )


@pytest.mark.parametrize("conflict", ["original", "bridge"])
def test_conflicting_fragment_refinements_restore_the_original_map(
    conflict: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Isolate rejection of a conflicting placement refinement. Exact-island
    # mapping can now finish these originals before that separate stage runs.
    monkeypatch.setattr(fragments, "_matching_pieces", lambda *args: [])
    _, blocks = _reads()
    cancel = CancellationToken()
    aligned = align_starts(blocks, WANTED, None, 6, cancel)
    assert aligned is not None
    mappings = [PairMapping(array("i", range(WORDS)), {}, 0)]
    mappings.extend(
        map_read(aligned.reads[0], read, cancel) for read in aligned.reads[1:]
    )
    target = 9
    assert mappings[target].positions[DISPUTED_WORD] == UNKNOWN
    before = [array("i", mapping.positions) for mapping in mappings]
    bridge_maps = list(mappings)
    if conflict == "bridge":
        positions = array("i", mappings[target].positions)
        positions[DISPUTED_WORD] = DISPUTED_WORD + 2
        bridge_maps[target] = replace(mappings[target], positions=positions)
    original_mapper = placement.map_from_fragment
    refinements = []

    def conflicting_mapping(
        reference: WordRead,
        observed: WordRead,
        reference_start: int,
        observed_start: int,
        cancel: CancellationToken,
    ) -> PairMapping:
        mapping = original_mapper(
            reference, observed, reference_start, observed_start, cancel
        )
        if observed.acquisition_id != 10:
            return mapping
        refinements.append(mapping.positions[DISPUTED_WORD])
        if conflict == "bridge" or mapping.positions[DISPUTED_WORD] == UNKNOWN:
            return mapping
        positions = array("i", mapping.positions)
        positions[0] = 2
        return replace(mapping, positions=positions)

    monkeypatch.setattr(placement, "map_from_fragment", conflicting_mapping)
    result = placement.place_fragments(
        blocks,
        aligned,
        mappings,
        WANTED,
        6,
        cancel,
        bridge_maps=bridge_maps,
    )

    assert DISPUTED_WORD in refinements
    assert result.maps[target].positions == before[target]
    assert result.reads[target] == aligned.reads[target]
    assert all(
        mapping.positions == old for mapping, old in zip(mappings, before, strict=True)
    )


def test_cancelled_fragment_placement_does_not_return_partial_results() -> None:
    _, blocks = _reads()
    cancel = CancellationToken()
    cancel.cancel()

    with pytest.raises(JobCancelled):
        reconstruct(blocks, WANTED, None, 6, cancel)
