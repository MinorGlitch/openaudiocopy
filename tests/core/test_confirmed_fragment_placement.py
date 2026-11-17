"""Directed placement uses confirmed coordinates without recycling its donors."""

import random
from array import array
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.secure import placement, reconstruction
from openaudiocopy.core.extraction.secure.agreement import ReadAgreement
from openaudiocopy.core.extraction.secure.alignment import Anchor, align_read
from openaudiocopy.core.extraction.secure.bridges import BridgeMappings
from openaudiocopy.core.extraction.secure.checks import check_recovery
from openaudiocopy.core.extraction.secure.fragments import (
    UNKNOWN,
    PairMapping,
    WordRead,
)
from openaudiocopy.core.extraction.secure.placement import (
    PlacedReads,
    ReadPlacement,
    ReferenceRead,
)
from openaudiocopy.core.extraction.secure.start_alignment import word_read
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
)


def staged_originals(kind: str = "productive") -> tuple[bytes, list[ReadBlock]]:
    truth = random.Random(77402).randbytes(2000 * 4)
    blocks = []

    def add(pcm: bytes, start: int = 0, masks: bytes | None = None) -> None:
        blocks.append(
            ReadBlock(
                "directed-placement",
                SectorAddress(start),
                pcm,
                len(blocks) + 1,
                True,
                masks,
            )
        )

    for _ in range(3):
        add(truth)
    for index in range(6):
        if kind == "root_below_majority" and index == 0:
            add(random.Random(5).randbytes(64))
        else:
            add(truth[:64])
    for index in range(7):
        body = bytearray(truth[: (2000 if index < 2 else 800) * 4])
        if kind == "unrooted_mutual_cohort":
            body[:64] = random.Random(index + 900).randbytes(64)
        prefix = random.Random(77403 + index).randbytes((5000 + 2 * index) * 2)
        masks = None
        if kind == "later_key_below_majority" and index >= 2:
            flags = bytearray((len(prefix) + len(body)) // 4)
            first = len(prefix) // 4 + 588
            flags[first:] = bytes([15]) * (len(flags) - first)
            masks = bytes(flags)
        add(prefix + bytes(body), masks=masks)
    add(truth[588 * 4 :], start=1)
    return truth, blocks


def test_late_original_uses_established_coordinates_without_a_new_drive_read() -> None:
    truth, blocks = staged_originals()
    wanted = SampleRange(SampleFramePosition(588), SampleFramePosition(2000))
    anchor = Anchor(SampleFramePosition(0), truth[:64])
    token = CancellationToken()
    aligned = [
        item
        for block in blocks
        if (item := align_read(block, wanted, anchor, 588, token)) is not None
    ]
    before = tuple(blocks)
    result = check_recovery(
        blocks, aligned, wanted, anchor, token, inherited_reads=len(blocks)
    )
    assert result.agreement.pcm == truth[588 * 4 :]
    assert tuple(blocks) == before
    assert any(
        item.acquisition_id == 17
        for span in result.sources
        for item in span.observations
    )
    originals = {block.acquisition_id: block for block in blocks}
    used = {}
    for span in result.sources:
        assert len({item.acquisition_id for item in span.observations}) >= 6
        for item in span.observations:
            block = originals[item.acquisition_id]
            offset = item.word_offset * 2
            assert (
                block.pcm[offset : offset + span.source.frames * 4]
                == truth[span.source.start * 4 : span.source.end * 4]
            )
            for index in range(span.source.frames * 2):
                identity = (item.acquisition_id, item.word_offset + index)
                position = span.source.start * 2 + index
                assert identity not in used or used[identity] == position
                used[identity] = position


@pytest.mark.parametrize(
    "kind",
    ["root_below_majority", "later_key_below_majority", "unrooted_mutual_cohort"],
)
def test_unestablished_cohorts_cannot_create_their_own_coordinates(kind: str) -> None:
    truth, blocks = staged_originals(kind)
    wanted = SampleRange(SampleFramePosition(588), SampleFramePosition(2000))
    anchor = Anchor(SampleFramePosition(0), truth[:64])
    token = CancellationToken()
    aligned = [
        item
        for block in blocks
        if (item := align_read(block, wanted, anchor, 588, token)) is not None
    ]
    result = check_recovery(
        blocks, aligned, wanted, anchor, token, inherited_reads=len(blocks)
    )
    assert not result.agreement.confirmed
    assert result.agreement.unresolved == (
        SampleRange(SampleFramePosition(0), SampleFramePosition(1412)),
    )


def key_fixture() -> tuple[bytes, list[ReadBlock], PlacedReads]:
    pcm = random.Random(58273).randbytes(256)
    blocks = [
        ReadBlock("confirmed-keys", SectorAddress(0), pcm, index + 1, True)
        for index in range(10)
    ]
    reads = tuple(word_read(block, 0) for block in blocks[:9])
    maps = [PairMapping(array("i", range(128)), {}, 0) for _ in reads]
    return pcm, blocks, PlacedReads(reads, maps, 1)


@pytest.mark.parametrize("change", ["insert", "delete", "internal_insert"])
def test_confirmed_keys_follow_original_words_across_output_displacements(
    change: str,
) -> None:
    pcm, _, placed = key_fixture()
    if change == "insert":
        origins = array("i", [UNKNOWN, UNKNOWN, *range(128)])
        chosen = b"\x13\x74\x26\x85" + pcm
        expected = {0, 32, 64, 96}
    elif change == "delete":
        origins = array("i", range(2, 128))
        chosen = pcm[4:]
        expected = {32, 64, 96}
    else:
        origins = array("i", [*range(16), UNKNOWN, UNKNOWN, *range(16, 128)])
        chosen = pcm[:32] + b"\x13\x74\x26\x85" + pcm[32:]
        expected = {32, 64, 96}
    keys = placement.confirmed_fragments(
        placed, [origins], 0, ReadAgreement(chosen, ()), 10, 6, CancellationToken()
    )
    assert {index for index, _ in keys} == expected
    assert all(key == pcm[index * 2 : (index + 32) * 2] for index, key in keys)


@pytest.mark.parametrize(
    "reason", ["unresolved", "ordering", "changed_value", "duplicate_origin"]
)
def test_unverified_output_cannot_authorize_a_new_key(reason: str) -> None:
    pcm, _, placed = key_fixture()
    origins = array("i", range(128))
    span = SampleRange(SampleFramePosition(8), SampleFramePosition(9))
    if reason == "unresolved":
        agreement = ReadAgreement.from_selection(pcm, (span,))
    elif reason == "ordering":
        agreement = ReadAgreement(pcm, (), ordering_conflicts=(span,))
    elif reason == "changed_value":
        agreement = ReadAgreement(bytes([pcm[0] ^ 1]) + pcm[1:], ())
    else:
        origins.extend([0, 1])
        agreement = ReadAgreement(pcm + pcm[:4], ())
    keys = placement.confirmed_fragments(
        placed, [origins], 0, agreement, 10, 6, CancellationToken()
    )
    assert 0 not in {index for index, _ in keys}
    assert 32 in {index for index, _ in keys}


@pytest.mark.parametrize(
    "failure", ["final_donor_contradiction", "lost_confirmed", "cancel"]
)
def test_transaction_withdraws_dependent_admissions_even_when_no_original_remains(
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    pcm, blocks, placed = key_fixture()
    wanted = SampleRange(SampleFramePosition(0), SampleFramePosition(64))
    baseline_agreement = ReadAgreement.from_selection(
        pcm, (SampleRange(SampleFramePosition(16), SampleFramePosition(64)),)
    )
    baseline = reconstruction._OrderedPlacement(
        placed,
        128,
        [array("i", range(128)) for _ in placed.reads],
        baseline_agreement,
        (),
    )
    extra = PlacedReads(
        (*placed.reads, word_read(blocks[-1], 0)),
        [*placed.maps, PairMapping(array("i", range(128)), {}, 0)],
        0,
    )
    calls = []
    before = [mapping.positions.tobytes() for mapping in placed.maps]

    def keys(current: PlacedReads, *args: object) -> tuple[tuple[int, bytes], ...]:
        index = 32 if current.unplaced_reads else 64
        return ((index, pcm[index * 2 : (index + 32) * 2]),)

    def admit(
        originals: list[ReadBlock],
        current: PlacedReads,
        start: int,
        fragments: tuple[tuple[int, bytes], ...],
        cancel: CancellationToken,
    ) -> PlacedReads | None:
        calls.append(tuple(index for index, _ in fragments))
        if current.unplaced_reads:
            return extra
        if failure == "cancel":
            cancel.cancel()
            cancel.check()
        return None

    def order(
        current: PlacedReads, *args: object, **kwargs: object
    ) -> reconstruction._OrderedPlacement:
        if current.unplaced_reads:
            return replace(baseline, placed=current)
        chosen = pcm
        if failure == "lost_confirmed":
            chosen = bytes([pcm[0] ^ 1]) + pcm[1:]
        return reconstruction._OrderedPlacement(
            current,
            128,
            [array("i", range(128)) for _ in current.reads],
            ReadAgreement(chosen, ()),
            (),
        )

    monkeypatch.setattr(reconstruction, "confirmed_fragments", keys)
    monkeypatch.setattr(reconstruction, "place_remaining_reads", admit)
    monkeypatch.setattr(reconstruction, "_order_placement", order)
    token = CancellationToken()
    if failure == "cancel":
        with pytest.raises(JobCancelled):
            reconstruction._place_from_confirmed(
                blocks, baseline, 0, wanted, 6, ((0, pcm[:64]),), token
            )
    else:
        result = reconstruction._place_from_confirmed(
            blocks, baseline, 0, wanted, 6, ((0, pcm[:64]),), token
        )
        assert result.placed.reads == baseline.placed.reads
        assert result.agreement.confirmed == baseline.agreement.confirmed
        assert result.placed.ordering_conflicts
    assert calls[0] == (0, 32)
    if failure != "lost_confirmed":
        assert calls[1] == (0, 32, 64)
    assert before == [mapping.positions.tobytes() for mapping in placed.maps]


def test_initial_constraints_remain_when_a_refused_original_is_reconsidered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pcm, blocks, placed = key_fixture()
    wanted = SampleRange(SampleFramePosition(0), SampleFramePosition(64))
    baseline = reconstruction._OrderedPlacement(
        placed,
        128,
        [array("i", range(128)) for _ in placed.reads],
        ReadAgreement(pcm, ()),
        (),
    )
    calls = []

    def refuse(
        block: ReadBlock,
        reference: ReferenceRead,
        fragments: tuple[tuple[int, bytes], ...],
        cancel: CancellationToken,
    ) -> ReadPlacement:
        calls.append(tuple(index for index, _ in fragments))
        assert (0, pcm[:64]) in fragments
        return ReadPlacement(
            word_read(block, 0),
            None,
            conflicting=True,
            ordering_conflicts=((0, 128),),
        )

    monkeypatch.setattr(placement, "refine_read", refuse)
    result = reconstruction._place_from_confirmed(
        blocks, baseline, 0, wanted, 6, ((0, pcm[:64]),), CancellationToken()
    )
    assert calls and result.placed.reads == placed.reads
    assert result.placed.ordering_conflicts == ((0, 128),)


def test_bridge_global_ordering_evidence_blocks_dependent_key_admission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    truth, blocks = staged_originals()
    wanted = SampleRange(SampleFramePosition(588), SampleFramePosition(2000))
    anchor = Anchor(SampleFramePosition(0), truth[:64])
    prepare = reconstruction.prepare_bridges

    def bridge_evidence(
        reads: tuple[WordRead, ...],
        maps: list[PairMapping],
        cancel: CancellationToken,
    ) -> BridgeMappings:
        result = prepare(reads, maps, cancel)
        # A failed pair search can retain positive evidence independently of
        # its unchanged maps. It must reach key authorization immediately.
        return replace(result, ordering_conflicts=((0, len(maps[0].positions)),))

    monkeypatch.setattr(reconstruction, "prepare_bridges", bridge_evidence)
    token = CancellationToken()
    aligned = [
        item
        for block in blocks
        if (item := align_read(block, wanted, anchor, 588, token)) is not None
    ]
    result = check_recovery(
        blocks, aligned, wanted, anchor, token, inherited_reads=len(blocks)
    )
    assert sum(part.frames for part in result.agreement.confirmed) == 212
    assert result.agreement.ordering_conflicts
    assert all(
        item.acquisition_id != 17
        for span in result.sources
        for item in span.observations
    )
