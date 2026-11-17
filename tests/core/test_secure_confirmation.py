"""Clean PCM comparison and C2 acceptance share live and resumed policies."""

from dataclasses import replace
from pathlib import Path

import pytest
from core.test_secure_alignment_and_windows import TransformSession
from core.test_secure_reader import AVAILABLE, LOW, PCM, drive

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.saved_audio import SavedAudio
from openaudiocopy.core.extraction.secure.reader import PreviousReadError, SecureReader
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.recovery import ReadObservation, RecoveryStatus
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import FaultKind, ReadFault
from openaudiocopy.outputs.saved_audio import SavedAudioStore
from openaudiocopy.persistence.records import RecordCodec


@pytest.mark.parametrize("damaged_read", [1, 2])
@pytest.mark.parametrize("diagnostics", [False, True])
def test_pcm_disagreement_enters_recovery(damaged_read: int, diagnostics: bool) -> None:
    source = drive(
        (
            ReadFault(
                damaged_read, FaultKind.CORRUPT, corrupt_frames=(7,), disc_relative=True
            ),
        )
    )
    observations: list[ReadObservation] = []
    with source.open(source.layout.media_id) as session:
        reader = SecureReader(
            session,
            source.info,
            AVAILABLE,
            LOW,
            observe=observations.append if diagnostics else None,
        )
        result = reader.read(SectorAddress(0), SectorCount(1), CancellationToken())

    assert result.pcm == PCM[:2352]
    assert reader.report.attempts == 16
    assert reader.report.status == RecoveryStatus.RECOVERED
    if diagnostics:
        assert not any(value.accepted for value in observations[:-1])
        assert observations[1].recovering


@pytest.mark.parametrize(
    "fault",
    [FaultKind.C2_ERROR, FaultKind.READ_ERROR, FaultKind.SHORT_READ, FaultKind.CACHED],
)
def test_problem_in_initial_c2_read_requires_recovery(fault: FaultKind) -> None:
    source = drive((ReadFault(1, fault, c2_masks=((7, 0xF),)),))
    with source.open(source.layout.media_id) as session:
        reader = SecureReader(
            session, source.info, AVAILABLE, replace(LOW, use_c2=True)
        )
        result = reader.read(SectorAddress(0), SectorCount(1), CancellationToken())

    assert result.pcm == PCM[:2352]
    assert reader.report.attempts == 7
    assert reader.report.status == RecoveryStatus.RECOVERED


def test_duplicate_acquisition_is_not_a_confirmation() -> None:
    def duplicate(block: ReadBlock, call: int) -> ReadBlock:
        return replace(block, acquisition_id=1) if call == 2 else block

    source = drive()
    with source.open(source.layout.media_id) as session:
        reader = SecureReader(
            TransformSession(session, duplicate), source.info, AVAILABLE, LOW
        )
        result = reader.read(SectorAddress(0), SectorCount(1), CancellationToken())

    assert result.pcm == PCM[:2352]
    assert reader.report.attempts == 7
    assert reader.report.independent_reads == 6
    assert reader.report.nonfresh_reads == 1


def test_later_overlap_withdraws_incorrect_c2_clean_audio(tmp_path: Path) -> None:
    source = drive(
        (
            ReadFault(
                1, FaultKind.CORRUPT, corrupt_frames=(4 * 588 + 50,), disc_relative=True
            ),
        )
    )
    settings = replace(LOW, use_c2=True, align_reads=True)
    plan = make_plan(source.info, source.layout, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    saved = store.reading(ReadPass.COPY, 1)
    with source.open(source.layout.media_id) as session:
        reader = SecureReader(session, source.info, AVAILABLE, settings, saved=saved)
        first = reader.read(SectorAddress(4), SectorCount(1), CancellationToken())
        assert first.pcm != PCM[4 * 2352 : 5 * 2352]
        assert reader.report.status == RecoveryStatus.C2_CLEAN

        with pytest.raises(PreviousReadError):
            reader.read(SectorAddress(5), SectorCount(1), CancellationToken())

    assert saved.accepted(SectorAddress(4), SectorCount(1), CancellationToken()) is None
    assert store.snapshot().attempts
    assert all(item.recovering for item in store.snapshot().attempts)


@pytest.mark.parametrize("start", [0, 4, 11])
@pytest.mark.parametrize("c2", [False, True])
def test_clean_reads_stop_at_the_selected_requirement(start: int, c2: bool) -> None:
    source = drive()
    settings = replace(LOW, use_c2=c2)
    observations: list[ReadObservation] = []
    with source.open(source.layout.media_id) as session:
        transport = TransformSession(session, lambda block, call: block)
        reader = SecureReader(
            transport, source.info, AVAILABLE, settings, observe=observations.append
        )
        result = reader.read(SectorAddress(start), SectorCount(1), CancellationToken())

    required = 1 if c2 else 2
    assert result.pcm == PCM[start * 2352 : (start + 1) * 2352]
    assert [value.accepted for value in observations] == [False] * (required - 1) + [
        True
    ]
    assert reader.report.attempts == required
    assert reader.report.status == (
        RecoveryStatus.C2_CLEAN if c2 else RecoveryStatus.CONSISTENT
    )
    assert reader.report.baseline_sectors == reader.report.requested_sectors
    expected = {0: [(0, 3), (0, 2)], 4: [(4, 3), (3, 3)], 11: [(11, 1), (10, 2)]}
    assert transport.requests == expected[start][:required]


@pytest.mark.parametrize("attempt", [1, 2])
def test_cancellation_during_confirmation_does_not_return_audio(attempt: int) -> None:
    source = drive()
    token = CancellationToken()
    with source.open(source.layout.media_id) as session:
        reader = SecureReader(
            session,
            source.info,
            AVAILABLE,
            LOW,
            lambda value: token.cancel() if value.attempt == attempt else None,
        )
        with pytest.raises(JobCancelled):
            reader.read(SectorAddress(0), SectorCount(1), token)

    assert reader.report.attempts == attempt
    assert reader.report.status == RecoveryStatus.INCOMPLETE


@pytest.mark.parametrize("c2", [False, True])
@pytest.mark.parametrize("faulted", [False, True])
def test_resume_preserves_clean_or_recovery_state(
    tmp_path: Path, c2: bool, faulted: bool
) -> None:
    faults = ()
    if faulted:
        faults = (
            ReadFault(
                1,
                FaultKind.C2_ERROR if c2 else FaultKind.CORRUPT,
                c2_masks=((7, 0xF),),
                corrupt_frames=(7,),
            ),
        )
    source = drive(faults)
    settings = replace(LOW, use_c2=c2)
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(secure=settings),
    )
    store = SavedAudioStore.create(plan, tmp_path)

    def stop_after_packet(*_args: object) -> None:
        if reader.report.independent_reads == 1:
            raise JobCancelled()

    with source.open(source.layout.media_id) as session:
        reader = SecureReader(
            session,
            source.info,
            AVAILABLE,
            settings,
            saved=store.reading(ReadPass.COPY, 1),
            checkpoint=stop_after_packet,
        )
        with pytest.raises(JobCancelled):
            reader.read(SectorAddress(0), SectorCount(1), CancellationToken())
    codec = RecordCodec(SavedAudio)
    snapshot = codec.decode(codec.encode(store.snapshot()), SavedAudio)
    assert len(snapshot.attempts[0].observations) == 1
    assert snapshot.attempts[0].recovering == (faulted and c2)

    restored = SavedAudioStore.reopen(snapshot, plan, CancellationToken())
    clean_drive = drive()
    with clean_drive.open(clean_drive.layout.media_id) as session:
        resumed = SecureReader(
            session,
            clean_drive.info,
            AVAILABLE,
            settings,
            saved=restored.reading(ReadPass.COPY, 1),
        )
        result = resumed.read(SectorAddress(0), SectorCount(1), CancellationToken())
    assert result.pcm == PCM[:2352]
    if faulted:
        assert resumed.report.attempts == (6 if c2 else 15)
        assert resumed.report.status == RecoveryStatus.RECOVERED
    else:
        assert resumed.report.attempts == (0 if c2 else 1)
        expected = RecoveryStatus.C2_CLEAN if c2 else RecoveryStatus.CONSISTENT
        assert resumed.report.status == expected
