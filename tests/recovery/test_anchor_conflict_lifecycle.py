"""A later coherent overlap withdraws a wrong anchor through ordinary storage."""

from pathlib import Path

import pytest
from core.test_overlap_reconfirmation_review import (
    AVAILABLE,
    CURRENT,
    LAYOUT,
    PCM,
    PREVIOUS,
    SETTINGS,
)

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.extraction.saved_audio import PreviousRead, SavedAudio
from openaudiocopy.core.extraction.secure.reader import PreviousReadError, SecureReader
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.recovery import ReadMode, ReadObservation, RecoveryReport
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.demo.anchor_fault import ANCHOR_SHIFT_FRAMES, anchor_fault
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive
from openaudiocopy.outputs.saved_audio import SavedAudioStore
from openaudiocopy.persistence.records import RecordCodec


def scripted_drive() -> VirtualDrive:
    return VirtualDrive(
        LAYOUT,
        MemoryPcm(PCM),
        faults=tuple(
            fault
            for call in range(1, 6)
            if (fault := anchor_fault(call, CURRENT.start + 100)) is not None
        ),
    )


def saved_store(tmp_path: Path, drive: VirtualDrive) -> SavedAudioStore:
    plan = make_plan(
        drive.info,
        LAYOUT,
        [1],
        {},
        tmp_path,
        ExtractionSettings(
            read_mode=ReadMode.SECURE,
            secure=SETTINGS,
            use_accuraterip=False,
            use_ctdb=False,
        ),
    )
    return SavedAudioStore.create(plan, tmp_path)


def test_later_competing_originals_withdraw_tail_before_descendant_publication(
    tmp_path: Path,
) -> None:
    drive = scripted_drive()
    store = saved_store(tmp_path, drive)
    saved = store.reading(ReadPass.COPY, 1)
    token = CancellationToken()
    with drive.open(LAYOUT.media_id, cancel=token) as session:
        reader = SecureReader(
            session,
            drive.info,
            AVAILABLE,
            SETTINGS,
            saved=saved,
            block_sectors=SectorCount(1),
        )
        first = reader.read(SectorAddress(10), SectorCount(1), token)
        source = PREVIOUS.start + ANCHOR_SHIFT_FRAMES
        assert first.pcm == PCM[source * 4 : (source + 588) * 4]
        assert first.pcm != PCM[PREVIOUS.start * 4 : PREVIOUS.end * 4]
        with pytest.raises(PreviousReadError):
            reader.read(SectorAddress(11), SectorCount(1), token)

    assert saved.accepted(SectorAddress(10), SectorCount(2), token) is None
    assert saved.accepted(SectorAddress(10), SectorCount(1), token) is None
    assert saved.accepted(SectorAddress(11), SectorCount(1), token) is None
    assert PREVIOUS in reader.report.conflicting_order_ranges
    previous = saved.previous(PREVIOUS, LAYOUT.media_id, token)
    current = saved.previous(CURRENT, LAYOUT.media_id, token)
    assert previous is not None and current is not None
    assert len(previous.observations) >= 9
    assert len(current.observations) >= 6
    covering = tuple(
        block
        for block in current.observations
        if block.start * 588 <= PREVIOUS.start
        and block.start * 588 + len(block.pcm) // 4 >= PREVIOUS.end
    )
    assert tuple(block.pcm for block in previous.observations[2:]) == tuple(
        block.pcm for block in covering
    )


def test_six_competing_originals_survive_cancel_and_reject_saved_anchor_without_io(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    drive = scripted_drive()
    store = saved_store(tmp_path, drive)
    saved = store.reading(ReadPass.COPY, 1)
    token = CancellationToken()

    def interrupt(observation: ReadObservation) -> None:
        # Each three-command cycle has two packets covering the preceding tail.
        if observation.source == CURRENT and observation.attempt == 9:
            token.cancel()
            token.check()

    with drive.open(LAYOUT.media_id, cancel=token) as session:
        reader = SecureReader(
            session,
            drive.info,
            AVAILABLE,
            SETTINGS,
            saved=saved,
            observe=interrupt,
            block_sectors=SectorCount(1),
        )
        reader.read(SectorAddress(10), SectorCount(1), token)
        with pytest.raises(JobCancelled):
            reader.read(SectorAddress(11), SectorCount(1), token)

    codec = RecordCodec(SavedAudio)
    state = codec.decode(codec.encode(store.snapshot()), SavedAudio)
    assert state.previous_read is not None
    original_records = state.previous_read.observations
    assert len(original_records) == 8
    reopened = SavedAudioStore(state)
    restored = reopened.reading(ReadPass.COPY, 1)
    token = CancellationToken()
    clean_drive = VirtualDrive(LAYOUT, MemoryPcm(PCM))
    with clean_drive.open(LAYOUT.media_id, cancel=token) as session:
        monkeypatch.setattr(
            session, "read", lambda *args, **kwargs: pytest.fail("Unexpected new read")
        )
        resumed = SecureReader(
            session,
            clean_drive.info,
            AVAILABLE,
            SETTINGS,
            saved=restored,
            block_sectors=SectorCount(1),
        )
        with pytest.raises(PreviousReadError):
            resumed.check_saved_audio(CURRENT, token)
        assert resumed.report.attempts == 0

    assert restored.accepted(SectorAddress(10), SectorCount(2), token) is None
    previous = restored.previous(PREVIOUS, LAYOUT.media_id, token)
    assert previous is not None and len(previous.observations) == 8
    state = reopened.snapshot()
    attempt = next(item for item in state.attempts if item.source == PREVIOUS)
    assert attempt.observations == original_records
    assert PREVIOUS in resumed.report.conflicting_order_ranges


def test_interrupted_invalidation_cannot_revive_the_accepted_anchor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drive = scripted_drive()
    store = saved_store(tmp_path, drive)
    saved = store.reading(ReadPass.COPY, 1)
    token = CancellationToken()
    with drive.open(LAYOUT.media_id, cancel=token) as session:
        reader = SecureReader(
            session,
            drive.info,
            AVAILABLE,
            SETTINGS,
            saved=saved,
            block_sectors=SectorCount(1),
        )
        reader.read(SectorAddress(10), SectorCount(1), token)

        def interrupt(
            previous: PreviousRead,
            cancel: CancellationToken,
            *,
            position_disputed: bool = False,
        ) -> None:
            assert previous.source == PREVIOUS
            assert position_disputed
            assert PREVIOUS in reader.report.conflicting_order_ranges
            raise OSError("Interrupted anchor invalidation")

        monkeypatch.setattr(saved, "reject_previous_read", interrupt)
        with pytest.raises(OSError, match="Interrupted anchor invalidation"):
            reader.read(SectorAddress(11), SectorCount(1), token)

    codec = RecordCodec(SavedAudio, RecoveryReport)
    snapshot = codec.decode(codec.encode(store.snapshot()), SavedAudio)
    report = codec.decode(codec.encode(reader.report), RecoveryReport)
    assert snapshot.previous_read is not None
    records = snapshot.previous_read.observations
    assert len(records) >= 9
    assert PREVIOUS in report.conflicting_order_ranges
    reopened = SavedAudioStore(snapshot)
    restored = reopened.reading(ReadPass.COPY, 1)
    clean = VirtualDrive(LAYOUT, MemoryPcm(PCM))
    with clean.open(LAYOUT.media_id, cancel=token) as session:
        monkeypatch.setattr(
            session, "read", lambda *args, **kwargs: pytest.fail("Unexpected new read")
        )
        resumed = SecureReader(
            session,
            clean.info,
            AVAILABLE,
            SETTINGS,
            saved=restored,
            block_sectors=SectorCount(1),
        )
        with pytest.raises(PreviousReadError):
            resumed.check_saved_audio(CURRENT, token)
        assert resumed.report.attempts == 0

    assert restored.accepted(SectorAddress(10), SectorCount(1), token) is None
    assert restored.accepted(SectorAddress(11), SectorCount(1), token) is None
    pending = next(
        item for item in reopened.snapshot().attempts if item.source == PREVIOUS
    )
    assert pending.observations == records
