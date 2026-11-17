"""Capture later audio and revisit damage without streaming uncertain PCM."""

import hashlib
from pathlib import Path

import pytest
from core.test_secure_reader import PCM, drive
from recovery.jobs import resume_job, start_job

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, JobProgress, PassStatus
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.recovery import ReadMode, RecoveryQuality, SecureSettings
from openaudiocopy.core.models.units import SectorAddress, SectorCount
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
