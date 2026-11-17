"""Saved source ownership and Test/Copy separation through the real reader."""

from dataclasses import replace
from pathlib import Path

import pytest
from core.test_secure_alignment_and_windows import TransformSession
from core.test_secure_reader import AVAILABLE, LOW, PCM, drive

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.extraction.saved_audio import SavedReadStatus
from openaudiocopy.core.extraction.secure.reader import SecureReader, SecureReadError
from openaudiocopy.core.jobs.model import JobPhase, PassComparison
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.audio import GapPolicy
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.recovery import ReadMode, RecoveryQuality
from openaudiocopy.core.models.units import (
    SampleFrameOffset,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import FaultKind, ReadFault
from openaudiocopy.outputs.saved_audio import (
    SavedAudioStore,
    discard_saved_audio,
    validate_saved_audio,
)


def test_retry_reuses_accepted_blocks_but_rereads_the_candidate(tmp_path: Path) -> None:
    source = drive(
        tuple(
            ReadFault(
                call,
                FaultKind.CORRUPT,
                corrupt_frames=(2 * 588 + 7,),
                disc_relative=True,
            )
            for call in range(5, 21, 2)
        )
    )
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(read_mode=ReadMode.SECURE, secure=LOW),
    )
    saved = SavedAudioStore.create(plan, tmp_path)
    token = CancellationToken()
    with source.open(source.layout.media_id) as session:
        reader = SecureReader(
            session,
            source.info,
            AVAILABLE,
            LOW,
            saved=saved.reading(ReadPass.COPY, 1),
        )
        with pytest.raises(SecureReadError):
            reader.read(SectorAddress(0), SectorCount(12), token)

    snapshot = saved.snapshot()
    assert all(
        block.status == SavedReadStatus.ACCEPTED for block in snapshot.blocks[:-1]
    )
    assert snapshot.blocks[-1].status == SavedReadStatus.CANDIDATE
    # The failed packet retains its already checked frames as well as the two
    # complete sectors. Its one tied frame remains unavailable for secure reuse.
    assert sum(block.source.frames for block in snapshot.blocks[:-1]) == 10 * 588 - 1
    assert snapshot.blocks[-1].unresolved
    assert (
        saved.reading(ReadPass.COPY, 1).accepted(
            SectorAddress(2), SectorCount(8), token
        )
        is None
    )

    settings = replace(LOW, quality=RecoveryQuality.MEDIUM)
    retry_plan = replace(plan, settings=replace(plan.settings, secure=settings))
    saved = SavedAudioStore.reopen(snapshot, retry_plan, token)
    clean = drive()
    with clean.open(clean.layout.media_id) as session:
        retry = SecureReader(
            session,
            clean.info,
            AVAILABLE,
            settings,
            saved=saved.reading(ReadPass.COPY, 1),
        )
        result = retry.read(SectorAddress(0), SectorCount(12), token)

    assert result.pcm == PCM
    assert not result.fresh and result.acquisition_id is None
    assert retry.report.reused_frames == 2 * 588
    assert retry.report.attempts == retry.report.independent_reads == 20
    assert all(b.status == SavedReadStatus.ACCEPTED for b in saved.snapshot().blocks)
    # Replacing a candidate updates the same working file, without a revision copy.
    assert len(list(snapshot.path.parent.iterdir())) == 1
    assert not saved.snapshot().attempts
    discard_saved_audio(saved.snapshot(), token)
    assert not snapshot.path.parent.exists()


def test_saved_audio_is_scoped_to_track_and_pass(tmp_path: Path) -> None:
    source = drive()
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        tmp_path,
        operation=ExtractionOperation.TEST_COPY,
    )
    store = SavedAudioStore.create(plan, tmp_path)
    token = CancellationToken()
    test_audio = store.reading(ReadPass.TEST, 1)
    copy_audio = store.reading(ReadPass.COPY, 1)
    test_audio.save(SectorAddress(0), PCM[:2352], token)

    assert test_audio.accepted(SectorAddress(0), SectorCount(1), token) == PCM[:2352]
    assert copy_audio.accepted(SectorAddress(0), SectorCount(1), token) is None
    assert (
        store.reading(ReadPass.TEST, 2).accepted(
            SectorAddress(0), SectorCount(1), token
        )
        is None
    )

    copy_audio.save(SectorAddress(0), PCM[2352:4704], token)
    assert test_audio.accepted(SectorAddress(0), SectorCount(1), token) == PCM[:2352]
    assert (
        copy_audio.accepted(SectorAddress(0), SectorCount(1), token) == PCM[2352:4704]
    )


def test_candidate_cannot_be_reused_as_an_accepted_read(tmp_path: Path) -> None:
    source = drive()
    plan = make_plan(source.info, source.layout, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    token = CancellationToken()
    reading = store.reading(ReadPass.COPY, 1)
    reading.save(
        SectorAddress(0),
        PCM[:2352],
        token,
        unresolved=(SampleRange(SampleFramePosition(7), SampleFramePosition(8)),),
    )
    assert reading.accepted(SectorAddress(0), SectorCount(1), token) is None
    assert (
        reading.read(SectorAddress(0), SectorCount(1), token, candidates=True)
        == PCM[:2352]
    )


@pytest.mark.parametrize("change", ["offset", "insertion", "gap", "pass"])
def test_other_plans_cannot_reuse_saved_audio(tmp_path: Path, change: str) -> None:
    source = drive()
    plan = make_plan(source.info, source.layout, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    if change == "offset":
        other = replace(
            plan,
            settings=replace(plan.settings, read_offset_frames=SampleFrameOffset(47)),
        )
    elif change == "insertion":
        other = replace(plan, layout=replace(plan.layout, media_id="replacement"))
    elif change == "gap":
        other = replace(
            plan, settings=replace(plan.settings, gap_policy=GapPolicy.NEXT)
        )
    else:
        other = replace(plan, operation=ExtractionOperation.TEST_COPY)

    with pytest.raises(ValueError, match="different extraction plan"):
        SavedAudioStore.reopen(store.snapshot(), other, CancellationToken())


@pytest.mark.parametrize("change", ["bytes", "length", "replacement", "symlink"])
def test_changed_working_audio_cannot_be_reused_or_deleted(
    tmp_path: Path, change: str
) -> None:
    source = drive()
    plan = make_plan(source.info, source.layout, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    token = CancellationToken()
    store.reading(ReadPass.COPY, 1).save(SectorAddress(0), PCM[:2352], token)
    audio = store.snapshot()
    if change == "bytes":
        audio.path.write_bytes(bytes(2352))
    elif change == "length":
        audio.path.write_bytes(PCM)
    else:
        original = audio.path.with_name("original.pcm")
        audio.path.rename(original)
        if change == "replacement":
            audio.path.write_bytes(PCM[:2352])
        else:
            audio.path.symlink_to(original)

    with pytest.raises(ValueError):
        validate_saved_audio(audio, token)
    with pytest.raises(ValueError):
        discard_saved_audio(audio, token)
    assert audio.path.exists()


def test_cancelled_save_does_not_change_the_working_file(tmp_path: Path) -> None:
    source = drive()
    plan = make_plan(source.info, source.layout, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    before = store.snapshot()
    token = CancellationToken()
    token.cancel()
    with pytest.raises(JobCancelled):
        store.reading(ReadPass.COPY, 1).save(SectorAddress(0), PCM[:2352], token)
    assert store.snapshot() == before
    assert before.path.read_bytes() == b""


def test_all_nonfresh_reads_leave_no_candidate(tmp_path: Path) -> None:
    source = drive()
    plan = make_plan(source.info, source.layout, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    with source.open(source.layout.media_id) as session:
        reader = SecureReader(
            TransformSession(session, lambda block, _call: replace(block, fresh=False)),
            source.info,
            AVAILABLE,
            LOW,
            saved=store.reading(ReadPass.COPY, 1),
        )
        with pytest.raises(SecureReadError):
            reader.read(SectorAddress(0), SectorCount(1), CancellationToken())
    assert not store.snapshot().blocks
    assert store.snapshot().attempts[0].attempts == 16
    assert not store.snapshot().attempts[0].observations


def test_retry_carries_conflicts_and_cannot_accept_a_new_matching_triple(
    tmp_path: Path,
) -> None:
    # Sixteen alternating reads leave a tie. Another sixteen alternating reads
    # begin with a matching triple but must still finish unresolved overall.
    first = drive(
        tuple(
            ReadFault(i, FaultKind.CORRUPT, corrupt_frames=(7,), disc_relative=True)
            for i in range(1, 17, 2)
        )
    )
    plan = make_plan(first.info, first.layout, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    token = CancellationToken()
    with first.open(first.layout.media_id) as session:
        reader = SecureReader(
            session, first.info, AVAILABLE, LOW, saved=store.reading(ReadPass.COPY, 1)
        )
        with pytest.raises(SecureReadError):
            reader.read(SectorAddress(0), SectorCount(1), token)

    second = drive(
        tuple(
            ReadFault(i, FaultKind.CORRUPT, corrupt_frames=(7,), disc_relative=True)
            for i in (1, 2, 3, 5, 7, 9, 11, 13)
        )
    )
    with second.open(second.layout.media_id) as session:
        reader = SecureReader(
            session,
            second.info,
            AVAILABLE,
            replace(LOW, quality=RecoveryQuality.MEDIUM),
            saved=store.reading(ReadPass.COPY, 1),
        )
        with pytest.raises(SecureReadError):
            reader.read(SectorAddress(0), SectorCount(1), token)

    assert reader.report.attempts == 16
    attempt = store.snapshot().attempts[0]
    assert attempt.attempts == len(attempt.observations) == 32
    assert (
        store.reading(ReadPass.COPY, 1).accepted(
            SectorAddress(0), SectorCount(1), token
        )
        is None
    )

    with second.open(second.layout.media_id) as session:
        reader = SecureReader(
            session,
            second.info,
            AVAILABLE,
            replace(LOW, quality=RecoveryQuality.MEDIUM),
            saved=store.reading(ReadPass.COPY, 1),
        )
        with pytest.raises(SecureReadError):
            reader.read(SectorAddress(0), SectorCount(1), token)
    assert reader.report.attempts == 0
    assert store.snapshot().attempts[0].attempts == 32
    assert len(store.snapshot().attempts[0].observations) == 32


def test_cancellation_checkpoints_consumed_attempts(tmp_path: Path) -> None:
    source = drive(
        tuple(
            ReadFault(i, FaultKind.CORRUPT, corrupt_frames=(7,), disc_relative=True)
            for i in range(1, 17, 2)
        )
    )
    plan = make_plan(source.info, source.layout, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    token = CancellationToken()
    with source.open(source.layout.media_id) as session:
        reader = SecureReader(
            session,
            source.info,
            AVAILABLE,
            LOW,
            lambda event: token.cancel() if event.attempt == 7 else None,
            saved=store.reading(ReadPass.COPY, 1),
        )
        with pytest.raises(JobCancelled):
            reader.read(SectorAddress(0), SectorCount(1), token)

    attempt = store.snapshot().attempts[0]
    assert attempt.attempts == len(attempt.observations) == 7
    assert not store.snapshot().blocks
    validate_saved_audio(store.snapshot(), CancellationToken())


def test_job_retains_test_and_copy_separately_for_a_later_attempt(
    tmp_path: Path,
) -> None:
    import wave

    source = drive(
        tuple(
            ReadFault(i, FaultKind.CORRUPT, corrupt_frames=(1183,), disc_relative=True)
            for i in range(15, 31, 2)
        )
    )
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(read_mode=ReadMode.SECURE, secure=LOW),
        operation=ExtractionOperation.TEST_COPY,
    )
    original = ExtractionJob(plan, source, CancellationToken()).run()
    assert original.phase == JobPhase.FAILED
    assert not original.outputs
    assert original.saved_audio is not None
    assert {block.kind for block in original.saved_audio.blocks} == {
        ReadPass.TEST,
        ReadPass.COPY,
    }

    staging = tmp_path / "retry"
    staging.mkdir()
    retry_plan = replace(
        plan,
        destination=staging,
        settings=replace(
            plan.settings, secure=replace(LOW, quality=RecoveryQuality.MEDIUM)
        ),
    )
    token = CancellationToken()
    store = SavedAudioStore.reopen(original.saved_audio, retry_plan, token)
    retried = ExtractionJob(retry_plan, drive(), token, saved_audio=store).run()
    assert retried.phase == JobPhase.COMPLETED, retried.failure
    assert retried.tracks[0].comparison == PassComparison.MATCH
    test = retried.tracks[0].pass_result(ReadPass.TEST)
    copy = retried.tracks[0].pass_result(ReadPass.COPY)
    assert test is not None and copy is not None
    assert test.read_commands == 0 and test.recovery.reused_frames == len(PCM) // 4
    # The failed first pass already captured the later blocks. Only the
    # unresolved middle block spends sixteen further attempts on Resume.
    assert copy.read_commands == 16 and copy.recovery.reused_frames == 4 * 588
    with wave.open(str(retried.outputs[0].path), "rb") as output:
        assert output.readframes(output.getnframes()) == PCM
    assert retried.saved_audio is not None
    discard_saved_audio(retried.saved_audio, token)
