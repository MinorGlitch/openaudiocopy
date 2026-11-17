"""Independent ordering passes may complete compatible original positions."""

import random
from array import array
from dataclasses import replace
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.secure import fragments, reconstruction
from openaudiocopy.core.extraction.secure.fragments import (
    DELETED,
    UNKNOWN,
    PairMapping,
)
from openaudiocopy.core.extraction.secure.positions import word_positions
from openaudiocopy.core.extraction.secure.read_positions import (
    OrderedReadPositions,
    capture_positions,
    reconcile_positions,
)
from openaudiocopy.core.extraction.secure.reader import SecureReader, SecureReadError
from openaudiocopy.core.extraction.secure.start_alignment import word_read
from openaudiocopy.core.extraction.secure.templates import preserves_and_extends
from openaudiocopy.core.extraction.secure.word_order import order_words
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.recovery import RecoveryQuality, SecureSettings
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.devices.virtual import FaultKind, MemoryPcm, ReadFault, VirtualDrive
from openaudiocopy.outputs.saved_audio import SavedAudioStore

WANTED = SampleRange(SampleFramePosition(0), SampleFramePosition(120))


def _originals() -> tuple[bytes, list[ReadBlock]]:
    expected = random.Random(42781).randbytes(600 * 4)
    wrong = bytearray(expected)
    for frame in (50, 90):
        wrong[frame * 4] ^= 0x5B
    blocks = [
        ReadBlock(
            "positions",
            SectorAddress(0),
            expected if index < 9 else bytes(wrong),
            acquisition_id=index + 1,
            fresh=True,
        )
        for index in range(16)
    ]
    return expected[: WANTED.frames * 4], blocks


def _snapshot(
    blocks: list[ReadBlock],
    omitted: tuple[int, int],
) -> OrderedReadPositions:
    reads = tuple(word_read(block, 0) for block in blocks)
    maps = [PairMapping(word_positions(0, read.words), {}, 0) for read in reads]
    acquisition_id, frame = omitted
    maps[acquisition_id - 1].positions[frame * 2 : frame * 2 + 2] = array(
        "i", [UNKNOWN, UNKNOWN]
    )
    count, origins = order_words(reads, maps, 240, 6, CancellationToken())
    snapshot = capture_positions(
        blocks, reads, maps, count, origins, 0, 240, CancellationToken()
    )
    assert snapshot is not None
    return snapshot


def test_complementary_positions_revote_original_stereo_frames_once() -> None:
    expected, blocks = _originals()
    left = _snapshot(blocks, (9, 50))
    right = _snapshot(blocks, (8, 90))
    before = {key: array("i", row) for key, row in left.rows.items()}
    reads = tuple(word_read(block, 0) for block in blocks)
    baseline, _ = reconstruction.select_frames(
        240, list(left.rows.values()), reads, 0, WANTED, 6, CancellationToken()
    )
    assert baseline.unresolved == (
        SampleRange(SampleFramePosition(50), SampleFramePosition(51)),
    )

    result = reconcile_positions(left, right, blocks, WANTED, 6, CancellationToken())

    assert result is not None
    agreement, sources, positions = result
    assert agreement.pcm == expected
    assert preserves_and_extends(baseline, agreement, CancellationToken())
    assert positions.rows.keys() == left.rows.keys()
    assert left.rows == before
    for span in sources:
        ids = [source.acquisition_id for source in span.observations]
        assert len(ids) == len(set(ids))
        for source in span.observations:
            block = blocks[source.acquisition_id - 1]
            first = source.word_offset * 2
            assert (
                block.pcm[first : first + span.source.frames * 4]
                == expected[span.source.start * 4 : span.source.end * 4]
            )


@pytest.mark.parametrize("missing_ids", [range(7, 17), range(9, 17)])
def test_unplaced_originals_stay_in_the_majority_threshold(
    missing_ids: range,
) -> None:
    _, blocks = _originals()
    left = _snapshot(blocks, (9, 50))
    left = replace(
        left,
        rows={key: row for key, row in left.rows.items() if key not in missing_ids},
    )

    right = left
    left = replace(left, rows={key: array("i", row) for key, row in left.rows.items()})
    left.rows[1][20] = UNKNOWN

    result = reconcile_positions(left, right, blocks, WANTED, 6, CancellationToken())

    assert result is None  # Ordering itself cannot establish an all-read majority.


@pytest.mark.parametrize("boundary", [50, 240, 1200])
def test_only_packet_end_extensions_beyond_the_required_prefix_are_allowed(
    boundary: int,
) -> None:
    _, blocks = _originals()
    reads = tuple(word_read(block, 0) for block in blocks)
    maps = [PairMapping(word_positions(0, read.words), {}, 0) for read in reads]
    maps[1].insertions[boundary] = (boundary, 32)
    origins = [word_positions(0, 240) for _ in reads]

    result = capture_positions(
        blocks, reads, maps, 240, origins, 0, 240, CancellationToken()
    )

    assert (result is not None) == (boundary == 1200)


@pytest.mark.parametrize("slip", ["deleted", "discontinuity", "nonconstant"])
def test_sample_slip_paths_cannot_be_combined(slip: str) -> None:
    _, blocks = _originals()
    reads = tuple(word_read(block, 0) for block in blocks)
    maps = [PairMapping(word_positions(0, read.words), {}, 0) for read in reads]
    origins = [word_positions(0, 240) for _ in reads]
    if slip == "deleted":
        maps[1].positions[10] = DELETED
    elif slip == "discontinuity":
        maps[1] = replace(maps[1], discontinuities=1)
    else:
        origins[1][200] += 2

    result = capture_positions(
        blocks, reads, maps, 240, origins, 0, 240, CancellationToken()
    )

    assert result is None


def test_cancelled_reconciliation_does_not_mutate_input_rows() -> None:
    _, blocks = _originals()
    left = _snapshot(blocks, (9, 50))
    right = _snapshot(blocks, (8, 90))
    before = {key: array("i", row) for key, row in left.rows.items()}
    cancel = CancellationToken()
    cancel.cancel()

    with pytest.raises(JobCancelled):
        reconcile_positions(left, right, blocks, WANTED, 6, cancel)

    assert left.rows == before


def _burst_drive(
    *, unplaced: bool = False, attempts: int = 16
) -> tuple[bytes, VirtualDrive]:
    """Two authored periodic-damage regions, independent of captured drive audio."""
    expected = random.Random(981).randbytes(12 * 2352)
    rng = random.Random(345)
    faults = []
    for index in range(attempts):
        positions = []
        for zone in (300, 1300):
            pattern = rng.choice((0, 1, 2, 4, 8, 3, 6, 12))
            positions.extend(
                2 * 588 + zone + cycle * 24 + group * 6 + offset
                for cycle in range(12)
                for group in range(4)
                if pattern & (1 << group)
                for offset in (0, 2, 4)
            )
        if unplaced and index % 2 == 0:
            positions = list(range(12 * 588))
        faults.append(
            ReadFault(
                call=index + 1,
                kind=FaultKind.CORRUPT,
                corrupt_frames=tuple(positions),
                disc_relative=True,
            )
        )

    layout = DiscLayout(
        media_id="original-position-bursts",
        tracks=(DiscTrack(1, SectorAddress(0), SectorAddress(12)),),
        lead_out=SectorAddress(12),
    )
    return expected, VirtualDrive(layout, MemoryPcm(expected), faults=tuple(faults))


_AVAILABLE = SampleRange(SampleFramePosition(0), SampleFramePosition(12 * 588))
_SECURE = SecureSettings(quality=RecoveryQuality.LOW, align_reads=False)


@pytest.mark.parametrize("reconcile", [False, True])
@pytest.mark.parametrize("short_pieces", [False, True])
def test_virtual_burst_recovery_revotes_actual_original_packets(
    reconcile: bool, short_pieces: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    expected, drive = _burst_drive()
    if not reconcile:
        monkeypatch.setattr(
            reconstruction, "reconcile_positions", lambda *args, **kwargs: None
        )
    if not short_pieces:
        monkeypatch.setattr(fragments, "_matching_pieces", lambda *args: [])
    captured: list[ReadBlock] = []

    with drive.open(drive.layout.media_id) as session:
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
        reader = SecureReader(session, drive.info, _AVAILABLE, _SECURE)
        if not reconcile and not short_pieces:
            with pytest.raises(SecureReadError):
                reader.read(SectorAddress(2), SectorCount(4), CancellationToken())
            assert reader.report.unresolved_ranges
        else:
            result = reader.read(SectorAddress(2), SectorCount(4), CancellationToken())
            assert result.pcm == expected[2 * 2352 : 6 * 2352]
            assert reader.report.reconstructed_spans

    assert reader.report.attempts == reader.report.independent_reads == 16
    assert len(captured) == 16
    originals = {block.acquisition_id: block for block in captured}
    for span in reader.report.reconstructed_spans:
        ids = [item.acquisition_id for item in span.observations]
        assert len(ids) == len(set(ids)) and len(ids) >= 9
        for item in span.observations:
            block = originals[item.acquisition_id]
            first = item.word_offset * 2
            assert item.read_start == block.start
            assert (
                block.pcm[first : first + span.source.frames * 4]
                == expected[span.source.start * 4 : span.source.end * 4]
            )


@pytest.mark.parametrize("quality", [RecoveryQuality.LOW, RecoveryQuality.HIGH])
def test_virtual_unplaced_reads_do_not_become_an_extra_reconstruction_vote(
    quality: RecoveryQuality,
    tmp_path: Path,
) -> None:
    _, drive = _burst_drive(unplaced=True, attempts=quality.attempts)
    plan = make_plan(drive.info, drive.layout, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    wanted = SampleRange(SampleFramePosition(2 * 588), SampleFramePosition(6 * 588))
    with drive.open(drive.layout.media_id) as session:
        reader = SecureReader(
            session,
            drive.info,
            _AVAILABLE,
            replace(_SECURE, quality=quality),
            saved=store.reading(ReadPass.COPY, 1),
        )
        with pytest.raises(SecureReadError):
            reader.prepare(wanted, CancellationToken(), progress=lambda _: None)

    assert reader.report.attempts == reader.report.independent_reads == quality.attempts
    assert sum(item.work.attempts for item in store.snapshot().work) == quality.attempts
    assert reader.report.unresolved_ranges
    assert not reader.report.reconstructed_spans


def test_cancelled_revote_resumes_from_retained_packets_without_an_extra_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Exercise the reconciliation cancellation point even when shorter matching
    # pieces would let an earlier independent template finish this fixture.
    monkeypatch.setattr(fragments, "_matching_pieces", lambda *args: [])
    expected, drive = _burst_drive()
    plan = make_plan(drive.info, drive.layout, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    original_reconcile = reconstruction.reconcile_positions
    cancel = CancellationToken()

    def cancel_revote(*args: object, **kwargs: object) -> None:
        cancel.cancel()
        cancel.check()

    with drive.open(drive.layout.media_id) as session:
        monkeypatch.setattr(reconstruction, "reconcile_positions", cancel_revote)
        reader = SecureReader(
            session,
            drive.info,
            _AVAILABLE,
            _SECURE,
            saved=store.reading(ReadPass.COPY, 1),
        )
        with pytest.raises(JobCancelled):
            reader.read(SectorAddress(2), SectorCount(4), cancel)

    snapshot = store.snapshot()
    assert len(snapshot.attempts) == 1
    pending = snapshot.attempts[0]
    assert pending.attempts == len(pending.observations) == 16
    assert not pending.assessed
    restored = SavedAudioStore.reopen(snapshot, plan, CancellationToken())
    monkeypatch.setattr(reconstruction, "reconcile_positions", original_reconcile)

    def unexpected_read(*args: object, **kwargs: object) -> ReadBlock:
        pytest.fail("Retained observations must settle without another acquisition")

    with drive.open(drive.layout.media_id) as session:
        monkeypatch.setattr(session, "read", unexpected_read)
        reader = SecureReader(
            session,
            drive.info,
            _AVAILABLE,
            _SECURE,
            saved=restored.reading(ReadPass.COPY, 1),
        )
        result = reader.read(SectorAddress(2), SectorCount(4), CancellationToken())

    assert result.pcm == expected[2 * 2352 : 6 * 2352]
    assert not restored.snapshot().attempts


def test_identical_positions_do_not_repeat_the_audio_vote(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openaudiocopy.core.extraction.secure import read_positions

    _, blocks = _originals()
    snapshot = _snapshot(blocks, (9, 50))

    def unexpected(*args: object, **kwargs: object) -> None:
        raise AssertionError("No additional positions need another ordering pass")

    monkeypatch.setattr(read_positions, "order_words", unexpected)
    assert (
        reconcile_positions(snapshot, snapshot, blocks, WANTED, 6, CancellationToken())
        is None
    )
