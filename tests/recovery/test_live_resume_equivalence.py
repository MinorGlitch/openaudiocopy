"""A serialized interruption preserves the live recovery decisions and quota."""

from pathlib import Path

import pytest
from core.test_complete_replacement_review import (
    AVAILABLE,
    DRIVE,
    EXPECTED,
    LAYOUT,
    ChangingMajority,
)

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.extraction.saved_audio import SavedAudio
from openaudiocopy.core.extraction.secure.reader import SecureReader
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.recovery import (
    ReadObservation,
    RecoveryQuality,
    SecureSettings,
)
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.outputs.saved_audio import SavedAudioStore
from openaudiocopy.persistence.records import RecordCodec


@pytest.mark.parametrize("cut", [16, 32])
@pytest.mark.parametrize("when", ["before_check", "after_check"])
def test_resume_matches_uninterrupted_later_majority_and_original_history(
    tmp_path: Path, cut: int, when: str
) -> None:
    settings = SecureSettings(quality=RecoveryQuality.HIGH, align_reads=False)
    baseline_plan = make_plan(DRIVE.info, LAYOUT, [1], {}, tmp_path)
    baseline = SavedAudioStore.create(baseline_plan, tmp_path)
    with DRIVE.open(LAYOUT.media_id) as native:
        session = ChangingMajority(native, 64, slip=True)
        reader = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            settings,
            saved=baseline.reading(ReadPass.COPY, 1),
        )
        expected = reader.read(SectorAddress(8), SectorCount(1), CancellationToken())
        assert expected.pcm == EXPECTED
        assert session.calls == 64

    plan = make_plan(DRIVE.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    token = CancellationToken()
    interrupted = False

    def published() -> None:
        nonlocal interrupted
        if when != "before_check" or interrupted:
            return
        due = any(
            attempt.attempts == cut
            and len(attempt.observations) == cut
            and attempt.check_after_reads == cut
            for attempt in store.snapshot().attempts
        )
        if due:
            interrupted = True
            token.cancel()
            token.check()

    def observe(event: ReadObservation) -> None:
        nonlocal interrupted
        if when == "after_check" and event.attempt == cut:
            interrupted = True
            token.cancel()
            token.check()

    store.changed = published
    with DRIVE.open(LAYOUT.media_id) as native:
        session = ChangingMajority(native, 64, slip=True)
        reader = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            settings,
            saved=store.reading(ReadPass.COPY, 1),
            observe=observe,
            checkpoint=lambda *_args: None,
        )
        with pytest.raises(JobCancelled):
            reader.read(SectorAddress(8), SectorCount(1), token)
        assert interrupted and session.calls == cut

    codec = RecordCodec(SavedAudio)
    snapshot = codec.decode(codec.encode(store.snapshot()), SavedAudio)
    assert len(snapshot.attempts) == 1
    assert snapshot.attempts[0].attempts == cut
    assert len(snapshot.attempts[0].observations) == cut
    assert snapshot.attempts[0].check_after_reads == (
        cut if when == "before_check" else None
    )
    resumed = SavedAudioStore.reopen(snapshot, plan, CancellationToken())
    with DRIVE.open(LAYOUT.media_id) as native:
        session = ChangingMajority(native, 64, slip=True, calls=cut)
        reader = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            settings,
            saved=resumed.reading(ReadPass.COPY, 1),
        )
        actual = reader.read(SectorAddress(8), SectorCount(1), CancellationToken())
        assert actual.pcm == expected.pcm
        assert session.calls == 64
        assert len(session.blocks) == reader.report.attempts == 64 - cut

    assert not resumed.snapshot().attempts
    # The completed overlap audit still has every original, with its original
    # command position, C2 data and distinct identity. Accepted PCM adds no vote.
    assert resumed.reading(ReadPass.COPY, 1).previous_read(
        LAYOUT.media_id, CancellationToken()
    ) == baseline.reading(ReadPass.COPY, 1).previous_read(
        LAYOUT.media_id, CancellationToken()
    )
