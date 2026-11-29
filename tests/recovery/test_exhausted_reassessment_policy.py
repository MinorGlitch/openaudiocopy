"""Saved-evidence reassessment does not create read quota or hide unresolved PCM."""

from dataclasses import replace
from pathlib import Path

import pytest
from core.test_secure_reader import AVAILABLE, LOW, PCM, drive

from openaudiocopy.application.recovery.retry import retry_qualities
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.saved_audio import ReadWork, UnresolvedRead
from openaudiocopy.core.extraction.secure import reader as reader_module
from openaudiocopy.core.extraction.secure.alignment import Anchor, Candidate
from openaudiocopy.core.extraction.secure.reader import SecureReader, SecureReadError
from openaudiocopy.core.extraction.secure.reconstruction import Reconstruction
from openaudiocopy.core.jobs.model import JobPhase, JobResult
from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.recovery import RecoveryQuality
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.outputs.saved_audio import SavedAudioStore


class ForbiddenReadSession:
    def __init__(self, layout: DiscLayout) -> None:
        self.layout = layout
        self.calls = 0

    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        self.calls += 1
        raise AssertionError("Exhausted saved reassessment issued a drive read")


@pytest.mark.parametrize("c2", [False, True])
@pytest.mark.parametrize("cancel_first", [False, True])
def test_maximum_exhausted_unresolved_history_never_issues_reads(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    c2: bool,
    cancel_first: bool,
) -> None:
    source = drive()
    settings = replace(LOW, quality=RecoveryQuality.EXTENDED, use_c2=c2)
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(secure=settings),
    )
    store = SavedAudioStore.create(plan, tmp_path)
    saved = store.reading(ReadPass.TEST, 1)
    wanted = SampleRange(SampleFramePosition(0), SampleFramePosition(588))
    changed = bytearray(PCM)
    changed[100 * 4] ^= 0x55
    flags = bytearray(len(PCM) // 4)
    flags[100] = 15
    originals = tuple(
        ReadBlock(
            media_id=source.layout.media_id,
            start=SectorAddress(0),
            pcm=bytes(changed) if not c2 and index % 2 else PCM,
            acquisition_id=index + 1,
            fresh=True,
            c2_masks=bytes(flags) if c2 else None,
        )
        for index in range(128)
    )
    saved.save_work(ReadWork(source=wanted, attempts=128), CancellationToken())
    saved.failed(
        UnresolvedRead(
            wanted, 128, originals, (wanted,), assessed=True, recovering=True
        ),
        CancellationToken(),
    )
    snapshot = store.snapshot()
    session = ForbiddenReadSession(source.layout)

    if cancel_first:
        check = reader_module.check_recovery

        def cancelled_check(
            observations: list[ReadBlock],
            candidates: list[Candidate],
            wanted: SampleRange,
            anchor: Anchor | None,
            cancel: CancellationToken,
            *,
            align_reads: bool = True,
            required: int = 6,
            inherited_reads: int = 0,
            prepare_candidate: bool = False,
            subdivision_reads: tuple[int, ...] = (),
            position_disputed: bool = False,
            rejected_originals: int = 0,
        ) -> Reconstruction:
            cancel.cancel()
            return check(
                observations,
                candidates,
                wanted,
                anchor,
                cancel,
                align_reads=align_reads,
                required=required,
                inherited_reads=inherited_reads,
                prepare_candidate=prepare_candidate,
                subdivision_reads=subdivision_reads,
                position_disputed=position_disputed,
                rejected_originals=rejected_originals,
            )

        token = CancellationToken()
        with monkeypatch.context() as patch:
            patch.setattr(reader_module, "check_recovery", cancelled_check)
            reader = SecureReader(
                session, source.info, AVAILABLE, settings, saved=saved
            )
            with pytest.raises(JobCancelled):
                reader.read(SectorAddress(0), SectorCount(1), token)
        assert reader.report.attempts == reader.report.independent_reads == 0

    for _ in range(2):
        reader = SecureReader(session, source.info, AVAILABLE, settings, saved=saved)
        with pytest.raises(SecureReadError):
            reader.read(SectorAddress(0), SectorCount(1), CancellationToken())

        assert reader.report.attempts == reader.report.independent_reads == 0
        assert session.calls == 0
        pending = saved.previous(wanted, source.layout.media_id, CancellationToken())
        assert pending is not None
        assert pending.attempts == len(pending.observations) == 128
        assert pending.observations == originals
        assert any(span.start <= 100 < span.end for span in pending.unresolved)
        accepted = saved.accepted_portions(wanted, CancellationToken())
        assert all(
            not part.start <= 100 < part.start + part.frames for part in accepted
        )
    assert snapshot.attempts[0].attempts == 128
    assert snapshot.attempts[0].unresolved == (wanted,)


@pytest.mark.parametrize("quality", tuple(RecoveryQuality))
@pytest.mark.parametrize("retained", [False, True])
def test_retry_quality_prefers_remaining_quota_then_saved_only_reassessment(
    tmp_path: Path, quality: RecoveryQuality, retained: bool
) -> None:
    source = drive()
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(secure=replace(LOW, quality=quality)),
    )
    store = SavedAudioStore.create(plan, tmp_path)
    wanted = SampleRange(SampleFramePosition(0), SampleFramePosition(588))
    observations = (
        (ReadBlock(source.layout.media_id, SectorAddress(0), PCM, 1, True),)
        if retained
        else ()
    )
    store.reading(ReadPass.TEST, 1).save_work(
        ReadWork(source=wanted, attempts=quality.attempts), CancellationToken()
    )
    store.reading(ReadPass.TEST, 1).failed(
        UnresolvedRead(
            wanted,
            quality.attempts,
            observations,
            (wanted,),
            assessed=True,
            recovering=True,
        ),
        CancellationToken(),
    )
    failed = JobResult(
        job_id=plan.job_id,
        phase=JobPhase.FAILED,
        virtual_source=True,
        tracks=(),
        directory=tmp_path,
        saved_audio=store.snapshot(),
    )
    higher = tuple(item for item in RecoveryQuality if item.attempts > quality.attempts)
    expected = higher or ((quality,) if retained else ())

    assert retry_qualities(plan, failed) == expected
    assert retry_qualities(plan, replace(failed, phase=JobPhase.COMPLETED)) == ()
