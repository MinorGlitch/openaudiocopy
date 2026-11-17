"""Keep established original positions when another pass orders the suffix."""

import random
from array import array
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.secure import reconstruction
from openaudiocopy.core.extraction.secure.fragments import (
    DELETED,
    UNKNOWN,
    PairMapping,
    WordRead,
)
from openaudiocopy.core.extraction.secure.positions import word_positions
from openaudiocopy.core.extraction.secure.read_positions import (
    OrderedReadPositions,
    capture_positions,
    reconcile_positions,
)
from openaudiocopy.core.extraction.secure.reader import SecureReader
from openaudiocopy.core.extraction.secure.start_alignment import word_read
from openaudiocopy.core.extraction.secure.templates import preserves_and_extends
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

WANTED = SampleRange(SampleFramePosition(0), SampleFramePosition(120))


def _originals() -> tuple[bytes, list[ReadBlock]]:
    expected = random.Random(81772).randbytes(588 * 4)
    wrong = bytearray(expected)
    for frame in (50, 90):
        wrong[frame * 4] ^= 91
    blocks = [
        ReadBlock(
            "partial-prefix",
            SectorAddress(0),
            expected if i < 9 else bytes(wrong),
            acquisition_id=i + 1,
            fresh=True,
        )
        for i in range(16)
    ]
    return expected, blocks


def _snapshot(
    blocks: list[ReadBlock],
    *,
    prefix: int,
    missing: tuple[tuple[int, int], ...] = (),
) -> tuple[
    OrderedReadPositions, tuple[WordRead, ...], list[PairMapping], list[array[int]]
]:
    reads = tuple(word_read(block, 0) for block in blocks)
    maps = [PairMapping(word_positions(0, read.words), {}, 0) for read in reads]
    if prefix < 240:
        for mapping in maps:
            mapping.positions[prefix:] = array("i", [UNKNOWN]) * (
                reads[0].words - prefix
            )
    for acquisition_id, frame in missing:
        maps[acquisition_id - 1].positions[frame * 2 : frame * 2 + 2] = array(
            "i", [UNKNOWN, UNKNOWN]
        )
    token = CancellationToken()
    count, origins = order_words(reads, maps, 240, 6, token)
    result = capture_positions(blocks, reads, maps, count, origins, 0, 240, token)
    assert result is not None
    return result, reads, maps, origins


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("prefix", [120, 121])
def test_partial_prefix_adds_only_established_original_coordinates(
    reverse: bool, prefix: int
) -> None:
    expected, blocks = _originals()
    partial, reads, _, origins = _snapshot(blocks, prefix=prefix)
    full, _, _, _ = _snapshot(blocks, prefix=240, missing=((9, 50),))
    frozen = {key: array("i", row) for key, row in partial.rows.items()}
    baseline, _ = reconstruction.select_frames(
        prefix, origins, reads, 0, WANTED, 6, CancellationToken()
    )

    pair = (full, partial) if reverse else (partial, full)
    result = reconcile_positions(*pair, blocks, WANTED, 6, CancellationToken())

    assert result is not None
    agreement, sources, merged = result
    assert agreement.pcm == expected[:480]
    assert preserves_and_extends(baseline, agreement, CancellationToken())
    assert partial.word_count == prefix and partial.rows == frozen
    assert all(len(row) == prefix for row in partial.rows.values())
    assert all(merged.rows[key] is not row for key, row in partial.rows.items())
    for span in sources:
        ids = [source.acquisition_id for source in span.observations]
        assert len(ids) == len(set(ids))
        for source in span.observations:
            original = blocks[source.acquisition_id - 1]
            start = source.word_offset * 2
            assert (
                original.pcm[start : start + span.source.frames * 4]
                == (expected[span.source.start * 4 : span.source.end * 4])
            )


def test_unknown_suffix_cannot_supply_a_vote() -> None:
    expected, blocks = _originals()
    partial, _, _, _ = _snapshot(blocks, prefix=120)
    full, _, _, _ = _snapshot(blocks, prefix=240, missing=((9, 50), (9, 90)))

    result = reconcile_positions(partial, full, blocks, WANTED, 6, CancellationToken())

    assert result is not None
    agreement, _, merged = result
    assert agreement.unresolved == (
        SampleRange(SampleFramePosition(90), SampleFramePosition(91)),
    )
    assert merged.rows[9][180:182] == array("i", [UNKNOWN, UNKNOWN])
    for part in agreement.confirmed:
        assert part.pcm == expected[part.start * 4 : (part.start + part.frames) * 4]


def test_two_unfinished_prefixes_cannot_establish_the_requested_suffix() -> None:
    _, blocks = _originals()
    left, _, _, _ = _snapshot(blocks, prefix=120)
    right, _, _, _ = _snapshot(blocks, prefix=180)
    assert (
        reconcile_positions(left, right, blocks, WANTED, 6, CancellationToken()) is None
    )


@pytest.mark.parametrize("change", ["origin", "offset", "conflict", "pcm", "c2"])
def test_partial_prefix_refuses_different_sources_or_positions(change: str) -> None:
    _, blocks = _originals()
    partial, _, _, _ = _snapshot(blocks, prefix=120)
    full, _, _, _ = _snapshot(blocks, prefix=240, missing=((9, 50),))
    if change == "origin":
        partial = replace(partial, first_word=1)
    elif change == "offset":
        rows = {key: array("i", row) for key, row in partial.rows.items()}
        rows[9] = array("i", (position + 2 for position in rows[9]))
        partial = replace(partial, rows=rows)
    elif change == "conflict":
        rows = {key: array("i", row) for key, row in partial.rows.items()}
        rows[9][20] += 1
        partial = replace(partial, rows=rows)
    else:
        changed = list(blocks)
        if change == "pcm":
            changed[0] = replace(changed[0], pcm=b"\x01" + changed[0].pcm[1:])
        else:
            changed[0] = replace(changed[0], c2_masks=bytes(588))
        blocks = changed

    assert (
        reconcile_positions(partial, full, blocks, WANTED, 6, CancellationToken())
        is None
    )


@pytest.mark.parametrize("change", ["deleted", "inserted", "compensated"])
def test_slips_outside_the_retained_prefix_still_prevent_reconciliation(
    change: str,
) -> None:
    _, blocks = _originals()
    _, reads, maps, origins = _snapshot(blocks, prefix=120)
    if change == "deleted":
        maps[0].positions[180] = DELETED
    elif change == "inserted":
        maps[0].insertions[180] = (180, 65)
    else:
        maps[0] = replace(maps[0], discontinuities=2)

    assert (
        capture_positions(
            blocks, reads, maps, 120, origins, 0, 240, CancellationToken()
        )
        is None
    )


def test_missing_original_does_not_lower_the_majority_requirement() -> None:
    _, blocks = _originals()
    partial, _, _, _ = _snapshot(blocks, prefix=120)
    partial = replace(
        partial, rows={key: row for key, row in partial.rows.items() if key != 9}
    )
    full, _, _, _ = _snapshot(blocks, prefix=240, missing=((9, 50),))

    result = reconcile_positions(partial, full, blocks, WANTED, 6, CancellationToken())

    assert result is not None
    assert result[0].unresolved == (
        SampleRange(SampleFramePosition(50), SampleFramePosition(51)),
    )


def test_cancelled_partial_merge_preserves_both_original_arrays() -> None:
    _, blocks = _originals()
    partial, _, _, _ = _snapshot(blocks, prefix=120)
    full, _, _, _ = _snapshot(blocks, prefix=240, missing=((9, 50),))
    before = [
        {key: array("i", row) for key, row in item.rows.items()}
        for item in (partial, full)
    ]
    token = CancellationToken()
    token.cancel()
    with pytest.raises(JobCancelled):
        reconcile_positions(partial, full, blocks, WANTED, 6, token)
    assert [partial.rows, full.rows] == before


def _burst_positions(seed: int, first_frame: int = 0) -> tuple[tuple[int, ...], ...]:
    rng = random.Random(seed)
    positions = [[] for _ in range(16)]
    for zone in (300, 1300):
        patterns = [0] * 16
        for group in range(4):
            for row in rng.sample(range(16), 7):
                patterns[row] |= 1 << group
        for row, pattern in enumerate(patterns):
            positions[row].extend(
                first_frame + zone + cycle * 24 + group * 6 + offset
                for cycle in range(12)
                for group in range(4)
                if pattern & (1 << group)
                for offset in (0, 2, 4)
            )
    return tuple(tuple(frames) for frames in positions)


def _burst_originals() -> tuple[bytes, list[ReadBlock]]:
    expected = random.Random(562981).randbytes(8 * 2352)
    blocks = []
    for index, frames in enumerate(_burst_positions(275002)):
        pcm = bytearray(expected)
        for frame in frames:
            pcm[frame * 4] ^= 1
        blocks.append(
            ReadBlock("partial-bursts", SectorAddress(0), bytes(pcm), index + 1, True)
        )
    return expected, blocks


@pytest.mark.parametrize("order", ["original", "reversed", "shuffled"])
def test_real_mapper_recovers_bursts_with_or_without_partial_position_reuse(
    order: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    expected, blocks = _burst_originals()
    if order == "reversed":
        blocks.reverse()
    elif order == "shuffled":
        random.Random(41).shuffle(blocks)
    before = tuple(blocks)
    wanted = SampleRange(SampleFramePosition(0), SampleFramePosition(2352))
    token = CancellationToken()
    actual = reconstruction.reconstruct(blocks, wanted, None, 6, token)
    assert actual.agreement.pcm == expected[: wanted.frames * 4]
    assert tuple(blocks) == before

    monkeypatch.setattr(reconstruction, "capture_positions", _discard_partial)
    previous = reconstruction.reconstruct(blocks, wanted, None, 6, token)
    # Exact islands now complete both variants. The separate snapshot tests
    # above still require and verify merging a genuinely incomplete prefix.
    assert previous.agreement.pcm == actual.agreement.pcm
    originals = {block.acquisition_id: block for block in blocks}
    for result in (actual, previous):
        assert result.sources
        for span in result.sources:
            selected = expected[span.source.start * 4 : span.source.end * 4]
            for source in span.observations:
                block = originals[source.acquisition_id]
                first = source.word_offset * 2
                assert block.pcm[first : first + len(selected)] == selected
    assert tuple(blocks) == before


def _discard_partial(
    blocks: list[ReadBlock],
    reads: tuple[WordRead, ...],
    maps: list[PairMapping],
    word_count: int,
    origins: list[array[int]],
    first_word: int,
    end_word: int,
    cancel: CancellationToken,
) -> OrderedReadPositions | None:
    if word_count != end_word:
        return None
    return capture_positions(
        blocks, reads, maps, word_count, origins, first_word, end_word, cancel
    )


@pytest.mark.parametrize("retain_partial", [False, True])
def test_virtual_reader_recovers_within_the_original_read_budget(
    retain_partial: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    expected = random.Random(562981).randbytes(12 * 2352)
    faults = tuple(
        ReadFault(
            call=index + 1,
            kind=FaultKind.CORRUPT,
            corrupt_frames=positions,
            disc_relative=True,
        )
        for index, positions in enumerate(_burst_positions(275016, 2 * 588))
    )
    layout = DiscLayout(
        "partial-prefix-drive",
        tracks=(DiscTrack(1, SectorAddress(0), SectorAddress(12)),),
        lead_out=SectorAddress(12),
    )
    drive = VirtualDrive(layout, MemoryPcm(expected), faults=faults)
    captured: list[ReadBlock] = []
    if not retain_partial:
        monkeypatch.setattr(reconstruction, "capture_positions", _discard_partial)

    with drive.open(layout.media_id) as session:
        original_read = session.read

        def record(
            start: SectorAddress,
            count: SectorCount,
            cancel: CancellationToken,
            *,
            bypass_cache: bool = False,
            c2: bool = False,
        ) -> ReadBlock:
            block = original_read(
                start, count, cancel, bypass_cache=bypass_cache, c2=c2
            )
            captured.append(block)
            return block

        monkeypatch.setattr(session, "read", record)
        reader = SecureReader(
            session,
            drive.info,
            SampleRange(SampleFramePosition(0), SampleFramePosition(12 * 588)),
            SecureSettings(quality=RecoveryQuality.LOW, align_reads=False),
        )
        # Additional exact islands make this acquisition recoverable even
        # without cross-template reuse; neither mode gets extra observations.
        result = reader.read(SectorAddress(2), SectorCount(4), CancellationToken())
        assert result.pcm == expected[2 * 2352 : 6 * 2352]
        assert not reader.report.unresolved_ranges

    assert reader.report.attempts == reader.report.independent_reads == 16
    assert len(captured) == 16
    originals = {block.acquisition_id: block for block in captured}
    for span in reader.report.reconstructed_spans:
        ids = [source.acquisition_id for source in span.observations]
        assert len(ids) == len(set(ids)) and len(ids) >= 9
        for source in span.observations:
            block = originals[source.acquisition_id]
            first = source.word_offset * 2
            assert (
                block.pcm[first : first + span.source.frames * 4]
                == (expected[span.source.start * 4 : span.source.end * 4])
            )
