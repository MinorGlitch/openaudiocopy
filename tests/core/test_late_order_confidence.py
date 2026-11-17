"""Later ordering evidence rechecks original coordinates before retaining PCM."""

import random
from array import array
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.secure import checks, reconstruction
from openaudiocopy.core.extraction.secure.agreement import ReadAgreement
from openaudiocopy.core.extraction.secure.alignment import Anchor, Candidate
from openaudiocopy.core.extraction.secure.bridges import ordered_reference_prefix
from openaudiocopy.core.extraction.secure.fragments import (
    DELETED,
    UNAVAILABLE,
    UNKNOWN,
    PairMapping,
    WordRead,
)
from openaudiocopy.core.extraction.secure.placement import PlacedReads
from openaudiocopy.core.extraction.secure.read_positions import (
    OrderedReadPositions,
    reconcile_positions,
)
from openaudiocopy.core.extraction.secure.start_alignment import (
    StartAlignedReads,
    word_read,
)
from openaudiocopy.core.extraction.secure.word_order import order_words
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
)


def span(first: int, last: int) -> SampleRange:
    return SampleRange(SampleFramePosition(first), SampleFramePosition(last))


def later_support() -> tuple[list[ReadBlock], PlacedReads, SampleRange]:
    pcm = random.Random(92037).randbytes(1200 * 4)
    blocks = []
    maps = []
    for index in range(6):
        start = 0 if index < 3 else 1
        frames = 1200 - start * 588
        blocks.append(
            ReadBlock(
                "later-order-support",
                SectorAddress(start),
                pcm[start * 2352 :],
                c2_masks=bytes(frames - 1) + b"\x0f",
                acquisition_id=index + 1,
                fresh=True,
            )
        )
        positions = array("i", [UNAVAILABLE]) * (start * 1176)
        positions.extend(range(frames * 2))
        maps.append(PairMapping(positions, {}, 0))
    return (
        blocks,
        PlacedReads(tuple(word_read(block, 0) for block in blocks), maps, 0),
        span(0, 1200),
    )


def attempt(
    blocks: list[ReadBlock],
    placed: PlacedReads,
    wanted: SampleRange,
    conflicts: tuple[SampleRange, ...] = (),
) -> reconstruction._Attempt:
    cancel = CancellationToken()
    ordered = reconstruction._order_placement(
        placed, 0, wanted, 6, cancel, output_conflicts=conflicts
    )
    return reconstruction._finish_attempt(
        ordered, blocks, wanted, 0, 6, cancel, prepare_candidate=False
    )


def test_late_warning_withdraws_suffix_even_when_later_frames_have_six_sources() -> (
    None
):
    blocks, placed, wanted = later_support()
    baseline = attempt(blocks, placed, wanted)
    assert baseline.result.agreement.unresolved == (span(1199, 1200),)
    assert any(len(item.observations) == 6 for item in baseline.result.sources)

    result = reconstruction._recheck_attempt(
        baseline,
        (span(10, 11),),
        blocks,
        wanted,
        6,
        CancellationToken(),
        prepare_candidate=False,
    )

    assert result.result.agreement.unresolved == (span(10, 1200),)
    assert all(item.source.end <= 10 for item in result.result.sources)
    assert baseline.result.agreement.unresolved == (span(1199, 1200),)


def test_template_warning_reassesses_both_original_mapping_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    blocks, placed, wanted = later_support()
    baseline = attempt(blocks, placed, wanted)
    alternative = attempt(blocks, placed, wanted, (span(10, 11),))
    monkeypatch.setattr(
        reconstruction, "_reconstruct_aligned", lambda *args, **kwargs: alternative
    )

    result = reconstruction._try_template(
        placed.reads[1],
        baseline,
        blocks,
        wanted,
        StartAlignedReads(placed.reads, 0, 0),
        6,
        CancellationToken(),
    )

    assert result.result.agreement.unresolved == (span(10, 1200),)
    assert all(item.source.end <= 10 for item in result.result.sources)


def test_mapping_warning_without_an_added_original_reassesses_existing_audio(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    blocks, placed, wanted = later_support()
    baseline = reconstruction._order_placement(
        placed, 0, wanted, 6, CancellationToken()
    )
    monkeypatch.setattr(
        reconstruction, "confirmed_fragments", lambda *args: ((32, b"key"),)
    )
    monkeypatch.setattr(
        reconstruction,
        "place_remaining_reads",
        lambda *args: replace(placed, ordering_conflicts=((20, 22),)),
    )

    result = reconstruction._place_from_confirmed(
        blocks, baseline, 0, wanted, 6, (), CancellationToken()
    )

    assert result.agreement.unresolved == (span(10, 1200),)
    assert all(item.source.end <= 10 for item in result.sources)


def test_output_warning_follows_deleted_words_instead_of_reference_indices() -> None:
    pcm = random.Random(103).randbytes(200)
    reads = [WordRead(1, 0, 0, pcm, bytes(100))]
    maps = [PairMapping(array("i", range(100)), {}, 0)]
    for index in range(6):
        end = 100 if index < 2 else 60
        observed = pcm[:40] + pcm[44 : end * 2]
        reads.append(WordRead(index + 2, 0, 0, observed, bytes(len(observed) // 2)))
        positions = array("i", range(20))
        positions.extend((DELETED, DELETED))
        positions.extend(range(20, end - 2))
        positions.extend([UNAVAILABLE] * (100 - end))
        maps.append(PairMapping(positions, {}, 1))

    count, origins = order_words(
        tuple(reads), maps, 90, 6, CancellationToken(), output_conflicts=((70, 72),)
    )

    assert count == 70
    assert origins[0][-1] == 71
    assert all(len(row) == 70 for row in origins)


def test_bridge_source_identification_keeps_its_own_required_minimum() -> None:
    pcm = random.Random(945).randbytes(256)
    reads = tuple(WordRead(index, 0, 0, pcm, bytes(128)) for index in range(3))
    maps = [PairMapping(array("i", range(128)), {}, 0) for _ in reads]

    count, _ = order_words(reads, maps, 128, 6, CancellationToken())

    assert count == 128
    assert ordered_reference_prefix(reads, maps, 6, 0, CancellationToken()) == 0


def test_reconciliation_cannot_restore_a_suffix_beyond_disputed_ordering() -> None:
    pcm = random.Random(732).randbytes(256)
    blocks = [
        ReadBlock(
            "reconcile-warnings",
            SectorAddress(0),
            pcm,
            acquisition_id=index,
            fresh=True,
        )
        for index in range(1, 4)
    ]
    rows = {index: array("i", range(128)) for index in range(1, 4)}
    right = OrderedReadPositions(0, 128, rows, tuple(blocks))
    left_rows = {index: array("i", row) for index, row in rows.items()}
    left_rows[1][60:62] = array("i", [UNKNOWN, UNKNOWN])
    left = replace(right, rows=left_rows)

    assert (
        reconcile_positions(left, right, blocks, span(0, 64), 6, CancellationToken())
        is not None
    )
    assert (
        reconcile_positions(
            left,
            right,
            blocks,
            span(0, 64),
            6,
            CancellationToken(),
            ordering_conflicts=(span(10, 11),),
        )
        is None
    )


def test_anchored_warning_withdraws_nominal_three_read_acceptance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pcm = bytes(range(8))
    blocks = [
        ReadBlock(
            "nominal-warning",
            SectorAddress(0),
            pcm,
            c2_masks=b"\x00\x0f",
            acquisition_id=index,
            fresh=True,
        )
        for index in range(1, 4)
    ]
    candidates = [Candidate(pcm, b"\x00\x0f") for _ in blocks]

    def reconstruct(
        observations: list[ReadBlock],
        wanted: SampleRange,
        anchor: Anchor | None,
        *args: object,
        output_conflicts: tuple[SampleRange, ...] = (),
        **kwargs: object,
    ) -> reconstruction.Reconstruction:
        if anchor is not None:
            output_conflicts = (span(0, 1),)
        return reconstruction.Reconstruction(
            anchor is not None,
            ReadAgreement(None, (span(0, 2),), ordering_conflicts=output_conflicts),
        )

    monkeypatch.setattr(checks, "reconstruct", reconstruct)
    monkeypatch.setattr(checks, "displaced_overlap", lambda *args: False)
    result = checks.check_recovery(
        blocks,
        candidates,
        span(0, 2),
        Anchor(SampleFramePosition(0), pcm),
        CancellationToken(),
        align_reads=False,
    )

    assert result.agreement.confirmed == ()
    assert result.agreement.unresolved == (span(0, 2),)
    assert result.agreement.ordering_conflicts == (span(0, 1),)


def test_external_warning_rechecks_support_and_preserves_ordered_suffix() -> None:
    pcm = random.Random(8314).randbytes(1176 * 4)
    blocks = []
    for index in range(6):
        flags = bytearray(1176)
        if index < 3:
            flags[598] = 15
        blocks.append(
            ReadBlock(
                "mapped-warning",
                SectorAddress(0),
                pcm,
                c2_masks=bytes(flags),
                acquisition_id=index + 1,
                fresh=True,
            )
        )
    wanted = span(588, 1176)
    anchor = Anchor(SampleFramePosition(0), pcm[:2352])
    baseline = reconstruction.reconstruct(
        blocks, wanted, anchor, 6, CancellationToken(), nominal_reads_from=6
    )
    assert baseline.agreement.pcm == pcm[2352:]

    result = reconstruction.reconstruct(
        blocks,
        wanted,
        anchor,
        6,
        CancellationToken(),
        nominal_reads_from=6,
        output_conflicts=(span(10, 11),),
    )

    assert result.agreement.unresolved == (span(10, 11),)
    assert sum(part.frames for part in result.agreement.confirmed) == 587
    assert all(
        not (item.source.start <= 598 < item.source.end) for item in result.sources
    )
