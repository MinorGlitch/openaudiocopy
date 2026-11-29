"""Capture later audio and revisit damage without streaming uncertain PCM."""

import hashlib
from pathlib import Path

import pytest
from core.test_secure_reader import AVAILABLE, PCM, drive
from recovery.jobs import resume_job, start_job

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.saved_audio import ReadWork, UnresolvedRead
from openaudiocopy.core.extraction.secure.reader import SecureReader
from openaudiocopy.core.jobs.model import JobPhase, JobProgress, PassStatus
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.recovery import (
    ReadMode,
    RecoveryProgress,
    RecoveryQuality,
    SecureSettings,
)
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.planning.plan import (
    ExtractionPlan,
    ExtractionSettings,
    make_plan,
)
from openaudiocopy.devices.virtual import FaultKind, ReadFault, VirtualDrive
from openaudiocopy.outputs.saved_audio import SavedAudioStore


def _faults(last: int) -> tuple[ReadFault, ...]:
    return tuple(
        ReadFault(
            call=call,
            kind=FaultKind.C2_ERROR,
            c2_masks=((2 * 588 + 7, 15),),
            disc_relative=True,
        )
        for call in range(1, last + 1)
    )


def _plan(
    source: VirtualDrive, tmp_path: Path, quality: RecoveryQuality
) -> ExtractionPlan:
    return make_plan(
        source.info,
        source.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(
            read_mode=ReadMode.SECURE,
            read_sectors=SectorCount(1),
            secure=SecureSettings(quality=quality, use_c2=True),
            use_accuraterip=False,
            use_ctdb=False,
        ),
        operation=ExtractionOperation.COPY,
    )


def test_later_pass_recovers_after_capturing_the_suffix_without_database(
    tmp_path: Path,
) -> None:
    source = drive(_faults(22))
    plan = _plan(source, tmp_path, RecoveryQuality.MEDIUM)
    visited = []

    def progress(event: JobProgress) -> None:
        if event.recovery is not None:
            visited.append((event.recovery.source.start, event.recovery.attempt))

    result = start_job(plan, source, CancellationToken(), progress)
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.tracks[0].digest is not None
    assert result.tracks[0].digest.sha256 == hashlib.sha256(PCM).hexdigest()
    first_later = next(
        index for index, (start, _) in enumerate(visited) if start >= 3 * 588
    )
    revisit = next(
        index
        for index, (start, attempt) in enumerate(visited)
        if start == 2 * 588 and attempt > 16
    )
    assert first_later < revisit
    assert max(attempt for start, attempt in visited if start == 2 * 588) <= 32


@pytest.mark.parametrize("quality", (RecoveryQuality.LOW, RecoveryQuality.MEDIUM))
def test_unresolved_middle_keeps_later_audio_without_success_or_output(
    tmp_path: Path, quality: RecoveryQuality
) -> None:
    source = drive(_faults(300))
    plan = _plan(source, tmp_path, quality)
    events = []
    result = start_job(plan, source, CancellationToken(), events.append)
    assert result.phase == JobPhase.FAILED
    assert not result.outputs
    assert result.tracks[0].passes[0].status == PassStatus.FAILED
    assert result.tracks[0].passes[0].digest is None
    assert max(event.track_done for event in events) == len(PCM) // 4 - 1
    assert result.saved_audio is not None
    store = SavedAudioStore.reopen(result.saved_audio, plan, CancellationToken())
    saved = store.reading(ReadPass.COPY, 1)
    assert (
        saved.accepted(SectorAddress(9), SectorCount(3), CancellationToken())
        == PCM[9 * 2352 :]
    )
    assert saved.accepted(SectorAddress(2), SectorCount(1), CancellationToken()) is None
    assert any(
        attempt.source.start == 2 * 588 and attempt.attempts == quality.attempts
        for attempt in result.saved_audio.attempts
    )


def test_cancelled_forward_pass_resumes_remaining_quota_and_keeps_history(
    tmp_path: Path,
) -> None:
    source = drive(_faults(300))
    plan = _plan(source, tmp_path, RecoveryQuality.MEDIUM)
    token = CancellationToken()

    def progress(event: JobProgress) -> None:
        if event.recovery is not None and event.recovery.source.start >= 3 * 588:
            token.cancel()

    previous = start_job(plan, source, token, progress)
    assert previous.phase == JobPhase.CANCELLED
    assert previous.saved_audio is not None
    damaged = next(
        attempt
        for attempt in previous.saved_audio.attempts
        if attempt.source.start == 2 * 588
    )
    assert damaged.attempts == 16
    assert not damaged.assessed
    resumed = resume_job(
        plan, drive(), RecoveryQuality.MEDIUM, CancellationToken(), lambda _event: None
    ).result
    assert resumed.phase == JobPhase.COMPLETED, resumed.failure
    assert resumed.tracks[0].digest is not None
    assert resumed.tracks[0].digest.sha256 == hashlib.sha256(PCM).hexdigest()
    assert resumed.earlier_attempts[0].phase == JobPhase.CANCELLED


def test_resume_spends_a_round_on_checked_partial_audio_before_later_damage(
    tmp_path: Path,
) -> None:
    source = drive(_faults(300))
    plan = _plan(source, tmp_path, RecoveryQuality.HIGH)
    token = CancellationToken()

    def stop_at_suffix(event: JobProgress) -> None:
        if event.recovery is not None and event.recovery.source.start >= 3 * 588:
            token.cancel()

    stopped = start_job(plan, source, token, stop_at_suffix)
    assert stopped.phase == JobPhase.CANCELLED
    assert stopped.saved_audio is not None
    damaged = next(a for a in stopped.saved_audio.attempts if a.source.start == 2 * 588)
    assert damaged.attempts == 16
    token = CancellationToken()
    observed = []

    def monitor(event: JobProgress) -> None:
        if event.recovery is None:
            return
        if event.recovery.source.start == damaged.source.start:
            observed.append(event.recovery)
        elif event.recovery.source.start > damaged.source.start:
            token.cancel()

    retried = resume_job(plan, drive(), RecoveryQuality.HIGH, token, monitor).result
    assert retried.phase == JobPhase.CANCELLED
    assert observed
    assert observed[0].attempt == 17
    assert all(17 <= event.attempt <= event.limit == 32 for event in observed)
    assert retried.saved_audio is not None
    assert all(
        part.pcm == PCM[part.start * 4 : (part.start + part.frames) * 4]
        for part in SavedAudioStore(retried.saved_audio)
        .reading(ReadPass.COPY, 1)
        .accepted_portions(damaged.source, CancellationToken())
    )


@pytest.mark.parametrize("accepted_siblings", [False, True])
def test_wholly_missing_child_revisits_its_partly_recovered_owner(
    tmp_path: Path, accepted_siblings: bool
) -> None:
    source = drive()
    plan = _plan(source, tmp_path, RecoveryQuality.HIGH)
    saved = SavedAudioStore.create(plan, tmp_path).reading(ReadPass.COPY, 1)
    token = CancellationToken()
    owner = SampleRange(SampleFramePosition(588), SampleFramePosition(4 * 588))
    child = SampleRange(SampleFramePosition(2 * 588), SampleFramePosition(3 * 588))
    originals = tuple(
        ReadBlock(
            source.layout.media_id,
            SectorAddress(1),
            PCM[2352 : 4 * 2352],
            index + 1,
            True,
            bytes(588) + bytes([15]) * 588 + bytes(588),
        )
        for index in range(16)
    )
    saved.save_work(ReadWork(owner, 16), token)
    saved.failed(
        UnresolvedRead(
            source=child,
            attempts=16,
            observations=originals,
            unresolved=(child,),
            recovering=True,
            inherited_reads=16,
            subdivision_reads=(16,),
        ),
        token,
    )
    # Confirmed audio outside the original region cannot qualify this child.
    saved.save(SectorAddress(0), PCM[:2352], token)
    if accepted_siblings:
        saved.save(SectorAddress(1), PCM[2352 : 2 * 2352], token)
        saved.save(SectorAddress(3), PCM[3 * 2352 : 4 * 2352], token)

    def stop_at_suffix(event: RecoveryProgress) -> None:
        if event.source.start >= owner.end:
            token.cancel()

    with source.open(source.layout.media_id) as session:
        reader = SecureReader(
            session,
            source.info,
            AVAILABLE,
            plan.settings.secure,
            stop_at_suffix,
            saved=saved,
        )
        with pytest.raises(JobCancelled):
            reader.prepare(AVAILABLE, token, lambda _: None)

    spent = next(work.attempts for work in saved.read_work() if work.source == owner)
    audio = saved.accepted(SectorAddress(2), SectorCount(1), CancellationToken())
    if accepted_siblings:
        assert 16 < spent <= 32
        assert audio == PCM[2 * 2352 : 3 * 2352]
    else:
        assert spent == 16
        assert audio is None
