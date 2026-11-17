"""Retry choices follow physical work, separately from inherited observations."""

from dataclasses import replace
from pathlib import Path

import pytest
from core.test_secure_subdivision import DRIVE, LAYOUT, SETTINGS, SOURCE

from openaudiocopy.application.recovery.retry import retry_qualities
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.saved_audio import ReadWork, UnresolvedRead
from openaudiocopy.core.jobs.model import JobPhase, JobResult
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.recovery import RecoveryQuality
from openaudiocopy.core.models.units import (
    SampleFrameCount,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
)
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.outputs.saved_audio import SavedAudioStore


@pytest.mark.parametrize(
    "quality,spent,local_attempts,expected",
    (
        (
            RecoveryQuality.LOW,
            16,
            32,
            (RecoveryQuality.MEDIUM, RecoveryQuality.HIGH, RecoveryQuality.EXTENDED),
        ),
        (RecoveryQuality.HIGH, 64, 20, (RecoveryQuality.EXTENDED,)),
        (RecoveryQuality.EXTENDED, 128, 20, (RecoveryQuality.EXTENDED,)),
    ),
)
def test_retry_choices_use_owner_work_and_keep_exhausted_offline_reassessment(
    tmp_path: Path,
    quality: RecoveryQuality,
    spent: int,
    local_attempts: int,
    expected: tuple[RecoveryQuality, ...],
) -> None:
    plan = make_plan(
        DRIVE.info,
        LAYOUT,
        [1],
        {},
        tmp_path,
        ExtractionSettings(secure=replace(SETTINGS, quality=quality)),
    )
    store = SavedAudioStore.create(plan, tmp_path)
    saved = store.reading(ReadPass.COPY, 1)
    owner = SampleRange(SampleFramePosition(20 * 588), SampleFramePosition(28 * 588))
    child = SampleRange(owner.start, SampleFramePosition(owner.start + 588))
    original = ReadBlock(
        LAYOUT.media_id,
        SectorAddress(20),
        SOURCE.read(child.start, SampleFrameCount(child.frames)),
        acquisition_id=1,
        fresh=True,
    )
    saved.save_work(ReadWork(owner, spent), CancellationToken())
    saved.failed(
        UnresolvedRead(
            source=child,
            attempts=local_attempts,
            observations=(original,),
            unresolved=(child,),
            recovering=True,
            assessed=True,
        ),
        CancellationToken(),
    )
    snapshot = store.snapshot()
    result = JobResult(
        job_id=plan.job_id,
        phase=JobPhase.FAILED,
        virtual_source=True,
        tracks=(),
        directory=tmp_path,
        saved_audio=snapshot,
    )
    assert retry_qualities(plan, result) == expected
    assert store.snapshot() == snapshot
