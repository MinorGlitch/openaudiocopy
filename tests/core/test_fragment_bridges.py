"""Original read fragments can establish positions without adding audio votes."""

import random
import struct
from array import array
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.secure import (
    bridges,
    fragments,
    placement,
    reconstruction,
)
from openaudiocopy.core.extraction.secure.agreement import ReadAgreement
from openaudiocopy.core.extraction.secure.fragments import (
    DELETED,
    UNAVAILABLE,
    UNKNOWN,
    PairMapping,
    WordRead,
    map_read,
)
from openaudiocopy.core.extraction.secure.frame_sources import select_frames
from openaudiocopy.core.extraction.secure.positions import word_positions
from openaudiocopy.core.extraction.secure.read_positions import (
    OrderedReadPositions,
    capture_positions,
    reconcile_positions,
)
from openaudiocopy.core.extraction.secure.reader import SecureReader, SecureReadError
from openaudiocopy.core.extraction.secure.start_alignment import (
    StartAlignedReads,
    align_starts,
    word_read,
)
from openaudiocopy.core.extraction.secure.word_order import order_words
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.recovery import RecoveryQuality, SecureSettings
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.devices.virtual import FaultKind, MemoryPcm, ReadFault, VirtualDrive

WORDS = 5880
WANTED = SampleRange(SampleFramePosition(0), SampleFramePosition(2352))


def _original() -> bytes:
    rng = random.Random(235541)
    return struct.pack(f"<{WORDS}H", *(rng.randrange(65536) for _ in range(WORDS)))


def _blocks() -> tuple[bytes, list[ReadBlock]]:
    original = _original()
    blocks = []

    for number in range(16):
        pcm = bytearray(original)
        if number < 7:
            faults = range(900, 1900, 48)
        elif number < 11:
            faults = range(912, 1900, 24)
        elif number == 11:
            faults = range(912, 1900, 48)
        else:
            faults = [2200 + number * 7]

        for word in faults:
            pcm[word * 2] ^= 0x5B

        blocks.append(
            ReadBlock(
                media_id="fragment-bridge",
                start=SectorAddress(0),
                pcm=bytes(pcm),
                acquisition_id=number + 1,
                fresh=True,
            )
        )

    return original, blocks


def _maps(reads: tuple[WordRead, ...]) -> list[PairMapping]:
    cancel = CancellationToken()
    return [
        PairMapping(array("i", range(reads[0].words)), {}, 0),
        *(map_read(reads[0], read, cancel) for read in reads[1:]),
    ]


def _select(
    reads: tuple[WordRead, ...],
    mappings: list[PairMapping],
    *,
    unplaced: int = 0,
) -> ReadAgreement:
    cancel = CancellationToken()
    count, origins = order_words(
        reads,
        mappings,
        WANTED.frames * 2,
        6,
        cancel,
        unplaced_reads=unplaced,
    )
    agreement, _ = select_frames(
        count,
        origins,
        reads,
        0,
        WANTED,
        6,
        cancel,
        unplaced_reads=unplaced,
    )
    return agreement


@pytest.mark.parametrize("permutation", ["original", "reverse", "dense_first", "mixed"])
def test_dense_substitution_patterns_recover_through_original_read_fragments(
    permutation: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Exercise the bridge stage with incomplete pair maps. The exact-island
    # mapper can independently recover this fixture and is tested separately.
    monkeypatch.setattr(fragments, "_matching_pieces", lambda *args: [])
    original, blocks = _blocks()
    if permutation == "reverse":
        blocks.reverse()
    elif permutation == "dense_first":
        blocks = blocks[7:] + blocks[:7]
    elif permutation == "mixed":
        random.Random(119).shuffle(blocks)

    reads = tuple(word_read(block, 0) for block in blocks)
    mappings = _maps(reads)
    before = [array("i", mapping.positions) for mapping in mappings]
    if permutation == "original":
        assert _select(reads, mappings).pcm is None

    placed = bridges.bridge_partial_maps(reads, mappings, CancellationToken())

    assert _select(reads, placed).pcm == original[: WANTED.frames * 4]
    assert all(
        mapping.positions == saved
        for mapping, saved in zip(mappings, before, strict=True)
    )
    assert len(placed) == len(reads) == 16


def test_placing_fragments_does_not_remove_unplaced_acquisitions_from_threshold() -> (
    None
):
    _, blocks = _blocks()
    reads = tuple(word_read(block, 0) for block in blocks)
    placed = bridges.bridge_partial_maps(reads, _maps(reads), CancellationToken())

    agreement = _select(reads, placed, unplaced=7)

    assert agreement.pcm is None
    assert any(region.start <= 450 < region.end for region in agreement.unresolved)


def test_c2_marked_bridge_does_not_supply_clean_matching_fragments() -> None:
    _, blocks = _blocks()
    flags = bytearray(WORDS // 2)
    flags[440:960] = b"\x0f" * 520
    blocks[11] = replace(blocks[11], c2_masks=bytes(flags))
    reads = tuple(word_read(block, 0) for block in blocks)
    placed = bridges.bridge_partial_maps(reads, _maps(reads), CancellationToken())

    assert _select(reads, placed).pcm is None


def _partial_fixture() -> tuple[tuple[WordRead, ...], list[PairMapping]]:
    pcm = _original()
    changed = bytearray(pcm)
    for word in range(100, 2000, 48):
        changed[word * 2] ^= 0x19
    reads = tuple(
        WordRead(
            acquisition_id=index + 1,
            read_start=0,
            word_offset=0,
            pcm=pcm if index == 0 else bytes(changed),
            flags=bytes(WORDS),
        )
        for index in range(4)
    )
    mappings = [PairMapping(array("i", range(WORDS)), {}, 0) for _ in reads]
    partial = array("i", range(WORDS))
    partial[64:] = array("i", [UNKNOWN]) * (WORDS - 64)
    mappings[-1] = PairMapping(partial, {}, 0, True)
    return reads, mappings


@pytest.mark.parametrize("conflict", ["existing", "new_path"])
def test_conflicting_bridge_positions_preserve_the_original_partial_map(
    conflict: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reads, mappings = _partial_fixture()
    calls: list[int] = []
    if conflict == "new_path":
        positions = array("i", mappings[2].positions)
        positions[:64] = array("i", [UNKNOWN]) * 64
        mappings[2] = PairMapping(positions, {}, 0, True)

    def contradictory_pair(
        reference: WordRead,
        observed: WordRead,
        cancel: CancellationToken,
    ) -> PairMapping:
        cancel.check()
        if observed.acquisition_id != 4:
            return map_read(reference, observed, cancel)
        calls.append(reference.acquisition_id)
        positions = array("i", range(WORDS))
        if conflict == "existing" or reference.acquisition_id == 3:
            positions = array("i", range(2, WORDS))
            positions.extend([UNAVAILABLE, UNAVAILABLE])
        return PairMapping(positions, {}, 0)

    monkeypatch.setattr(bridges, "map_read", contradictory_pair)
    placed = bridges.bridge_partial_maps(reads, mappings, CancellationToken())

    assert calls
    if conflict == "new_path":
        assert 3 in calls
    assert placed[-1].positions == mappings[-1].positions


@pytest.mark.parametrize("special", [DELETED, UNAVAILABLE, UNKNOWN])
def test_unavailable_bridge_coordinates_cannot_become_sample_positions(
    special: int,
) -> None:
    reads, mappings = _partial_fixture()
    # All potential bridges lack the same interval. Identical bytes cannot make
    # that interval placed by repeatedly admitting each other's new mappings.
    for index in range(3):
        positions = array("i", mappings[index].positions)
        positions[100:200] = array("i", [special]) * 100
        mappings[index] = PairMapping(positions, {}, 0)

    placed = bridges.bridge_partial_maps(reads, mappings, CancellationToken())

    assert placed[-1].positions[100:200] == array("i", [UNKNOWN]) * 100


@pytest.mark.parametrize("kind", ["slip", "insertion"])
def test_bridge_pairs_with_sample_slips_are_not_composed(
    kind: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reads, mappings = _partial_fixture()

    def slipped_pair(
        reference: WordRead,
        observed: WordRead,
        cancel: CancellationToken,
    ) -> PairMapping:
        cancel.check()
        return PairMapping(
            array("i", range(WORDS)),
            {100: (100, 2)} if kind == "insertion" else {},
            1 if kind == "slip" else 0,
        )

    monkeypatch.setattr(bridges, "map_read", slipped_pair)
    placed = bridges.bridge_partial_maps(reads, mappings, CancellationToken())

    assert placed[-1].positions == mappings[-1].positions


def test_cancelled_mapping_stops_before_returning_additional_positions() -> None:
    reads, mappings = _partial_fixture()
    cancel = CancellationToken()
    cancel.cancel()

    with pytest.raises(JobCancelled):
        bridges.bridge_partial_maps(reads, mappings, cancel)


def test_newly_placed_reads_do_not_become_bridges_in_the_same_round(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Isolate the long-fragment bridge path. Shorter matching pieces can now
    # place the fourth read directly through the original second read.
    monkeypatch.setattr(fragments, "_matching_pieces", lambda *args: [])
    original = _original()
    variants = []
    for kind in range(4):
        pcm = bytearray(original)
        if kind == 0:
            faults = range(900, 1900, 48)
        elif kind == 1:
            faults = range(912, 1900, 48)
        else:
            faults = range(912, 1900, 24)
        for word in faults:
            pcm[word * 2] ^= 0x5B
        if kind == 3:
            # This read matches the dense read at alternate substitutions but
            # cannot be mapped through the original, less damaged bridge.
            for word in range(912, 1900, 48):
                pcm[word * 2] ^= 0x36
        variants.append(bytes(pcm))

    reads = tuple(
        WordRead(index + 1, 0, 0, pcm, bytes(WORDS))
        for index, pcm in enumerate(variants)
    )
    mappings = _maps(reads)
    assert mappings[1].positions[1000] == 1000
    assert mappings[2].positions[1000] == UNKNOWN
    assert mappings[3].positions[1000] == UNKNOWN

    placed = bridges.bridge_partial_maps(reads, mappings, CancellationToken())

    assert placed[2].positions[1000] == 1000
    assert placed[3].positions[1000] == UNKNOWN


@pytest.mark.parametrize("shift", [-1, 1])
def test_actual_omitted_or_duplicated_words_are_not_composed_as_substitutions(
    shift: int,
) -> None:
    reads, mappings = _partial_fixture()
    original = reads[-1].pcm
    if shift < 0:
        changed = original[:2000] + original[2002:] + b"\x00\x00"
    else:
        changed = original[:2000] + original[2000:2002] + original[2000:-2]
    reads = (*reads[:-1], replace(reads[-1], pcm=changed))

    direct = map_read(reads[1], reads[-1], CancellationToken())
    assert direct.discontinuities == 1
    placed = bridges.bridge_partial_maps(reads, mappings, CancellationToken())

    assert placed[-1].positions == mappings[-1].positions


def test_word_offsets_are_relative_to_each_original_read() -> None:
    original, blocks = _blocks()
    prefix = _original()[:2352]
    reads = []
    for index, block in enumerate(blocks):
        if index % 2:
            block = replace(block, start=SectorAddress(-1), pcm=prefix + block.pcm)
            reads.append(word_read(block, 1176))
        else:
            reads.append(word_read(block, 0))
    aligned = tuple(reads)

    placed = bridges.bridge_partial_maps(aligned, _maps(aligned), CancellationToken())

    assert _select(aligned, placed).pcm == original[: WANTED.frames * 4]


def test_candidate_pair_mapping_is_bounded_per_partial_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reads, mappings = _partial_fixture()
    extras = tuple(replace(reads[1], acquisition_id=index) for index in range(5, 12))
    reads = (*reads[:-1], *extras, reads[-1])
    mappings = [
        *mappings[:-1],
        *(PairMapping(array("i", range(WORDS)), {}, 0) for _ in extras),
        mappings[-1],
    ]
    calls = 0

    def count_pair(
        reference: WordRead,
        observed: WordRead,
        cancel: CancellationToken,
    ) -> PairMapping:
        nonlocal calls
        calls += 1
        return map_read(reference, observed, cancel)

    monkeypatch.setattr(bridges, "map_read", count_pair)
    placed = bridges.bridge_partial_maps(reads, mappings, CancellationToken())

    assert 1 <= calls <= 4
    assert placed[-1].positions == array("i", range(WORDS))


def test_cancellation_during_search_preserves_original_maps() -> None:
    reads, mappings = _partial_fixture()
    before = [array("i", mapping.positions) for mapping in mappings]

    class CancelDuringSearch(CancellationToken):
        checks = 0

        def check(self) -> None:
            self.checks += 1
            if self.checks == 10:
                self.cancel()
            super().check()

    with pytest.raises(JobCancelled):
        bridges.bridge_partial_maps(reads, mappings, CancelDuringSearch())

    assert all(
        mapping.positions == saved
        for mapping, saved in zip(mappings, before, strict=True)
    )


def test_duplicate_bridge_paths_do_not_hide_a_distinct_useful_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = _original()
    changed = bytearray(original)
    for word in range(100, 2000, 48):
        changed[word * 2] ^= 0x19
    useful = bytearray(original)
    useful[960 * 2 : 1152 * 2] = changed[960 * 2 : 1152 * 2]

    packets = [original, *[bytes(changed)] * 4, bytes(useful), bytes(changed)]
    reads = tuple(
        WordRead(index + 1, 0, 0, pcm, bytes(WORDS))
        for index, pcm in enumerate(packets)
    )
    mappings = [PairMapping(array("i", range(WORDS)), {}, 0) for _ in reads]
    for index in range(1, 5):
        mappings[index].positions[1024:1088] = array("i", [UNKNOWN]) * 64
    mappings[-1].positions[64:] = array("i", [UNKNOWN]) * (WORDS - 64)
    before = [array("i", mapping.positions) for mapping in mappings]
    searched: list[int] = []

    def record_pair(
        reference: WordRead,
        observed: WordRead,
        cancel: CancellationToken,
    ) -> PairMapping:
        if observed.acquisition_id == 7:
            searched.append(reference.acquisition_id)
        return map_read(reference, observed, cancel)

    monkeypatch.setattr(bridges, "map_read", record_pair)
    placed = bridges.bridge_partial_maps(reads, mappings, CancellationToken())

    assert len(searched) == 2
    assert 6 in searched
    assert placed[-1].positions[1024:1088] == array("i", range(1024, 1088))
    assert len(placed) == len(reads) == 7
    assert all(
        mapping.positions == saved
        for mapping, saved in zip(mappings, before, strict=True)
    )


@pytest.mark.parametrize("mapping_seeds", [1, 4])
@pytest.mark.parametrize("cropped", [False, True])
def test_conflicting_later_anchor_discards_a_bridge_refinement(
    mapping_seeds: int,
    cropped: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original, blocks = _blocks()
    key_start, copied_start = 4128, 4360
    for index in range(7, 12):
        pcm = bytearray(blocks[index].pcm)
        pcm[key_start * 2 : (key_start + 32) * 2] = b"\x8f\x9c" * 32
        pcm[copied_start * 2 : (copied_start + 32) * 2] = original[
            key_start * 2 : (key_start + 32) * 2
        ]
        blocks[index] = replace(blocks[index], pcm=bytes(pcm))
        if cropped:
            blocks[index] = replace(
                blocks[index],
                start=SectorAddress(-1),
                pcm=original[-2352:] + blocks[index].pcm,
            )
    cancel = CancellationToken()
    aligned = align_starts(blocks, WANTED, None, 6, cancel)
    assert aligned is not None
    mappings = _maps(aligned.reads)
    before = [array("i", mapping.positions) for mapping in mappings]
    bridged = bridges.bridge_partial_maps(aligned.reads, mappings, cancel)
    bridge_before = [array("i", mapping.positions) for mapping in bridged]
    for index in range(7, 11):
        assert UNKNOWN in mappings[index].positions
        assert UNKNOWN not in bridged[index].positions
    monkeypatch.setattr(placement, "MAX_MAPPING_SEEDS", mapping_seeds)

    result = placement.place_fragments(
        blocks,
        aligned,
        mappings,
        WANTED,
        6,
        cancel,
        bridge_maps=bridged,
    )

    for index in range(7, 11):
        assert result.maps[index].positions == before[index]
        assert result.reads[index] == aligned.reads[index]
    assert all(
        mapping.positions == saved
        for mapping, saved in zip(mappings, before, strict=True)
    )
    assert all(
        mapping.positions == saved
        for mapping, saved in zip(bridged, bridge_before, strict=True)
    )


def test_absent_alternate_anchors_preserve_a_usable_bridge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, blocks = _blocks()
    cancel = CancellationToken()
    aligned = align_starts(blocks, WANTED, None, 6, cancel)
    assert aligned is not None
    mappings = _maps(aligned.reads)
    bridged = bridges.bridge_partial_maps(aligned.reads, mappings, cancel)
    assert mappings[7].positions != bridged[7].positions
    monkeypatch.setattr(placement, "supported_fragments", lambda *args: ())

    result = placement.place_fragments(
        blocks,
        aligned,
        mappings,
        WANTED,
        6,
        cancel,
        bridge_maps=bridged,
    )

    assert result.maps == bridged
    assert result.reads == aligned.reads


def test_cached_repetitions_do_not_supply_independent_fragment_support() -> None:
    layout = DiscLayout(
        "cached-fragments",
        (DiscTrack(1, SectorAddress(0), SectorAddress(5)),),
        SectorAddress(5),
    )
    drive = VirtualDrive(
        layout,
        MemoryPcm(_original()),
        faults=(ReadFault(1, FaultKind.CORRUPT, corrupt_frames=(450,)),),
        caches_audio=True,
    )
    available = SampleRange(SampleFramePosition(0), SampleFramePosition(2940))
    settings = SecureSettings(RecoveryQuality.LOW, bypass_cache=False)

    with drive.open(layout.media_id) as session:
        reader = SecureReader(session, drive.info, available, settings)
        with pytest.raises(SecureReadError):
            reader.read(SectorAddress(0), SectorCount(4), CancellationToken())

        assert reader.report.independent_reads == 1
        assert reader.report.reconstructed_frames == 0


POSITION_FRAMES = 64
POSITION_WORDS = POSITION_FRAMES * 2
POSITION_RANGE = SampleRange(SampleFramePosition(5880), SampleFramePosition(5944))


def _position_blocks() -> tuple[bytes, list[ReadBlock]]:
    expected = random.Random(883161).randbytes(200 * 2)
    blocks = []
    for index in range(16):
        pcm = bytearray(expected)
        if index >= 10:
            for frame in (20, 30):
                pcm[frame * 4] ^= 0x57
        blocks.append(
            ReadBlock(
                "coordinate-reconciliation",
                SectorAddress(10),
                bytes(pcm),
                acquisition_id=index + 1,
                fresh=True,
            )
        )
    return expected, blocks


def _position_snapshot(
    blocks: list[ReadBlock],
    missing: dict[int, set[int]] | None = None,
    *,
    included: tuple[int, ...] | None = None,
    raw_offset: int = 0,
    crop: int = 0,
) -> tuple[OrderedReadPositions, list[array[int]]]:
    reads = tuple(
        word_read(block, crop)
        for block in blocks
        if included is None or block.acquisition_id in included
    )
    origins = []
    for read in reads:
        positions = word_positions(
            raw_offset - crop, POSITION_WORDS + raw_offset - crop
        )
        for frame in (missing or {}).get(read.acquisition_id, set()):
            positions[frame * 2 : frame * 2 + 2] = array("i", [UNKNOWN, UNKNOWN])
        origins.append(positions)
    maps = [PairMapping(origin, {}, 0, True) for origin in origins]
    snapshot = capture_positions(
        blocks,
        reads,
        maps,
        POSITION_WORDS,
        origins,
        0,
        POSITION_WORDS,
        CancellationToken(),
    )
    assert snapshot is not None
    return snapshot, origins


def _position_agreement(
    snapshot: OrderedReadPositions,
    blocks: list[ReadBlock],
) -> ReadAgreement:
    reads = tuple(word_read(block, 0) for block in blocks)
    maps = [PairMapping(snapshot.rows[read.acquisition_id], {}, 0) for read in reads]
    count, origins = order_words(reads, maps, POSITION_WORDS, 6, CancellationToken())
    result, _ = select_frames(
        count, origins, reads, 0, POSITION_RANGE, 6, CancellationToken()
    )
    return result


def test_coordinate_reconciliation_preserves_audio_and_original_source_positions() -> (
    None
):
    expected, blocks = _position_blocks()
    left, left_origins = _position_snapshot(blocks, {1: {20}, 2: {20}})
    right, right_origins = _position_snapshot(blocks, {3: {30}, 4: {30}})
    original_blocks = tuple(blocks)
    original_rows = [array("i", row) for row in (*left_origins, *right_origins)]
    before = _position_agreement(left, blocks)
    after = reconcile_positions(
        left, right, blocks, POSITION_RANGE, 6, CancellationToken()
    )
    assert after is not None
    assert before.unresolved == (
        SampleRange(SampleFramePosition(20), SampleFramePosition(21)),
    )
    agreement, sources, merged = after
    assert agreement.pcm is not None
    assert agreement.pcm == expected[: POSITION_FRAMES * 4]
    assert all(
        part.pcm == agreement.pcm[part.start * 4 : (part.start + part.frames) * 4]
        for part in before.confirmed
    )
    by_id = {block.acquisition_id: block for block in blocks}
    assert sources
    for span in sources:
        relative = span.source.start - POSITION_RANGE.start
        actual = agreement.pcm[relative * 4 : (relative + span.source.frames) * 4]
        for source in span.observations:
            original = by_id[source.acquisition_id]
            assert source.read_start == original.start
            assert (
                original.pcm[
                    source.word_offset * 2 : source.word_offset * 2 + len(actual)
                ]
                == actual
            )
    assert tuple(blocks) == original_blocks
    assert original_rows == [*left_origins, *right_origins]
    assert all(merged.rows[key] is not value for key, value in left.rows.items())


def test_missing_acquisitions_remain_in_the_reconciled_vote_threshold() -> None:
    _, blocks = _position_blocks()
    included = (1, 2, 3, 4, 5, 6, 11, 12, 13)
    left, _ = _position_snapshot(blocks, included=included)
    right, _ = _position_snapshot(blocks, included=included)
    left.rows[1][2] = UNKNOWN
    result = reconcile_positions(
        left, right, blocks, POSITION_RANGE, 6, CancellationToken()
    )

    assert result is not None
    assert result[0].pcm is None
    assert any(region.start <= 20 < region.end for region in result[0].unresolved)
    assert len(result[2].rows) == len(blocks) == 16


@pytest.mark.parametrize("changed", ("pcm", "c2"))
def test_independent_snapshots_must_refer_to_the_same_original_bytes(
    changed: str,
) -> None:
    _, blocks = _position_blocks()
    left, _ = _position_snapshot(blocks)
    changed_blocks = list(blocks)
    if changed == "pcm":
        pcm = bytearray(blocks[0].pcm)
        pcm[8] ^= 0x61
        changed_blocks[0] = replace(blocks[0], pcm=bytes(pcm))
    else:
        flags = bytearray(len(blocks[0].pcm) // 4)
        flags[2] = 0xF
        changed_blocks[0] = replace(blocks[0], c2_masks=bytes(flags))
    right, _ = _position_snapshot(changed_blocks)

    assert (
        reconcile_positions(left, right, blocks, POSITION_RANGE, 6, CancellationToken())
        is None
    )


def test_cropped_and_uncropped_positions_share_original_word_coordinates() -> None:
    _, blocks = _position_blocks()
    flags = bytearray(len(blocks[0].pcm) // 4)
    flags[0] = 0xF
    blocks[0] = replace(blocks[0], c2_masks=bytes(flags))
    left, _ = _position_snapshot(blocks, raw_offset=1)
    right, _ = _position_snapshot(blocks, raw_offset=1, crop=1)

    assert left.rows == right.rows
    left.rows[2][8] = UNKNOWN
    result = reconcile_positions(
        left, right, list(reversed(blocks)), POSITION_RANGE, 6, CancellationToken()
    )
    assert result is not None
    first = next(
        span for span in result[1] if span.source.start == POSITION_RANGE.start
    )
    assert all(source.acquisition_id != 1 for source in first.observations)
    assert all(source.word_offset == 1 for source in first.observations)


def test_captured_positions_do_not_alias_input_or_reconciled_arrays() -> None:
    _, blocks = _position_blocks()
    left, origins = _position_snapshot(blocks, {1: {20}})
    right, _ = _position_snapshot(blocks)
    origins[0][10] = UNKNOWN
    assert left.rows[1][10] == 10
    result = reconcile_positions(
        left, right, blocks, POSITION_RANGE, 6, CancellationToken()
    )
    assert result is not None
    result[2].rows[1][10] = UNKNOWN
    assert left.rows[1][10] == right.rows[1][10] == 10


@pytest.mark.parametrize("duplicate", ("original", "placed"))
def test_duplicate_acquisition_ids_cannot_enter_a_position_snapshot(
    duplicate: str,
) -> None:
    _, blocks = _position_blocks()
    reads = tuple(word_read(block, 0) for block in blocks)
    origins = [word_positions(0, POSITION_WORDS) for _ in blocks]
    if duplicate == "original":
        blocks.append(blocks[0])
    else:
        reads = (*reads, reads[0])
        origins.append(array("i", origins[0]))
    maps = [PairMapping(origin, {}, 0) for origin in origins]

    assert (
        capture_positions(
            blocks,
            reads,
            maps,
            POSITION_WORDS,
            origins,
            0,
            POSITION_WORDS,
            CancellationToken(),
        )
        is None
    )


def test_disjoint_position_fragments_must_keep_the_same_original_offset() -> None:
    _, blocks = _position_blocks()
    left, _ = _position_snapshot(blocks)
    right, _ = _position_snapshot(blocks, raw_offset=2)
    for rows, keep in ((left.rows, range(0, 32)), (right.rows, range(96, 128))):
        for row in rows.values():
            for index in range(POSITION_WORDS):
                if index not in keep:
                    row[index] = UNKNOWN

    assert (
        reconcile_positions(left, right, blocks, POSITION_RANGE, 6, CancellationToken())
        is None
    )


def test_three_independent_position_snapshots_keep_intermediate_placement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected, blocks = _position_blocks()
    missing_sets = ({1, 2, 3, 4}, {3, 4, 5, 6}, {1, 2, 5, 6})
    attempts = []
    for missing in missing_sets:
        snapshot, _ = _position_snapshot(blocks, {number: {20} for number in missing})
        agreement = _position_agreement(snapshot, blocks)
        assert agreement.pcm is None
        attempts.append(
            reconstruction._Attempt(
                reconstruction.Reconstruction(True, agreement), snapshot
            )
        )
    reads = tuple(word_read(block, 0) for block in blocks)
    aligned = StartAlignedReads(reads, 0, 0)
    current = attempts[0]
    for template, alternative in zip(reads[1:3], attempts[1:], strict=True):
        monkeypatch.setattr(
            reconstruction,
            "_reconstruct_aligned",
            lambda *args, value=alternative, **kwargs: value,
        )
        current = reconstruction._try_template(
            template, current, blocks, POSITION_RANGE, aligned, 6, CancellationToken()
        )

    assert current.result.agreement.pcm == expected[: POSITION_FRAMES * 4]
