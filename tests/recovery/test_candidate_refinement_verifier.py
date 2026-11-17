"""Saved candidate refinement must preserve context and perform no drive work."""

from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest
from core.test_secure_reader import PCM, drive
from recovery import test_bit_candidate_integration as integration
from recovery.test_saved_portions import _range, _store

from openaudiocopy.application.extraction_tasks import validation
from openaudiocopy.application.recovery import database
from openaudiocopy.application.recovery.candidates import (
    CandidateAudio,
    refine_candidates,
)
from openaudiocopy.application.recovery.portions import candidate_portions
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import ReadBlock, ReadSession
from openaudiocopy.core.extraction.samples import PcmBlock
from openaudiocopy.core.extraction.saved_audio import (
    ReadWork,
    SavedReadStatus,
    UnresolvedRead,
)
from openaudiocopy.core.models.database_recovery import CollectedRead
from openaudiocopy.core.models.drive_speed import SpeedSettings
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.recovery import RecoveryReport
from openaudiocopy.core.models.units import SampleFramePosition, SectorAddress
from openaudiocopy.core.planning.plan import ExtractionPlan, make_plan
from openaudiocopy.outputs.repair_audio import RepairCapture
from openaudiocopy.outputs.saved_audio import SavedAudioStore


@pytest.mark.parametrize("spin_up", [False, True])
@pytest.mark.parametrize("overread", [False, True])
def test_refinement_does_not_reopen_or_prepare_the_drive(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    spin_up: bool,
    overread: bool,
) -> None:
    opened = []
    stage_opens = {}
    original_plan = integration.make_plan

    class CountedDrive(integration.BitDisagreementDrive):
        @contextmanager
        def open(
            self, media_id: str, *, cancel: CancellationToken | None = None
        ) -> Generator[ReadSession]:
            opened.append(self.read_commands)
            with super().open(media_id, cancel=cancel) as session:
                yield session

    def configure[**P](
        factory: Callable[P, ExtractionPlan],
    ) -> Callable[P, ExtractionPlan]:
        def plan(*args: P.args, **kwargs: P.kwargs) -> ExtractionPlan:
            result = factory(*args, **kwargs)
            return replace(
                result,
                settings=replace(
                    result.settings,
                    speed=SpeedSettings(spin_up=spin_up),
                    overread=overread,
                ),
            )

        return plan

    def count_opens[**P, R](operation: Callable[P, R], stage: str) -> Callable[P, R]:
        def measured(*args: P.args, **kwargs: P.kwargs) -> R:
            before = len(opened)
            try:
                return operation(*args, **kwargs)
            finally:
                assert stage not in stage_opens
                stage_opens[stage] = len(opened) - before

        return measured

    monkeypatch.setattr(
        validation, "check_disc", count_opens(validation.check_disc, "identity")
    )
    monkeypatch.setattr(
        database,
        "collect_candidates",
        count_opens(database.collect_candidates, "collection"),
    )
    monkeypatch.setattr(
        database,
        "refine_candidates",
        count_opens(database.refine_candidates, "refinement"),
    )
    monkeypatch.setattr(integration, "BitDisagreementDrive", CountedDrive)
    monkeypatch.setattr(integration, "make_plan", configure(original_plan))
    integration._recover(
        tmp_path,
        frame=4000,
        correction=0,
        pattern="distributed",
        expected=True,
    )

    assert stage_opens == {"identity": 1, "collection": 1, "refinement": 0}
    assert len(opened) == 1 + sum(stage_opens.values())


def test_candidate_spanning_two_retained_histories_uses_both_contexts(
    tmp_path: Path,
) -> None:
    store, saved = _store(tmp_path)
    cancel = CancellationToken()
    representative = bytearray(PCM[: 2 * 2352])
    representative[100 * 4] ^= 1
    representative[700 * 4] ^= 1
    for first, frame in ((0, 100), (588, 700)):
        observations = []
        for identity in range(16):
            observed = bytearray(PCM[: 3 * 2352])
            observed[frame * 4] ^= 1 << (identity % 4)
            observations.append(
                ReadBlock("disc", SectorAddress(0), bytes(observed), identity + 1, True)
            )
        saved.save_work(
            ReadWork(source=_range(first, first + 588), attempts=16), cancel
        )
        saved.failed(
            UnresolvedRead(
                source=_range(first, first + 588),
                attempts=16,
                observations=tuple(observations),
                unresolved=(_range(frame, frame + 1),),
                recovering=True,
            ),
            cancel,
        )
    saved.save(
        SectorAddress(0),
        bytes(representative),
        cancel,
        unresolved=(_range(0, 1176),),
    )
    record = next(
        block
        for block in store.snapshot().blocks
        if block.status == SavedReadStatus.CANDIDATE
    )
    before = store.snapshot()

    result = candidate_portions(
        saved,
        record,
        _range(0, 1176),
        bytes(representative),
        cancel,
        media_id="disc",
        align=False,
        record_conflicts=lambda _: None,
        record_ordering_conflicts=lambda _: None,
        prepare_candidate=True,
    )

    assert result.pcm == PCM[: 2 * 2352]
    assert result.uncertain == (_range(100, 101), _range(700, 701))
    assert store.snapshot().attempts == before.attempts
    assert saved.accepted_portions(_range(0, 1176), cancel) == ()


@pytest.mark.parametrize("observed", [False, True])
@pytest.mark.parametrize("cancelled", [False, True])
def test_same_candidate_and_cancelled_refinement_preserve_original_coverage(
    tmp_path: Path, observed: bool, cancelled: bool
) -> None:
    source = drive()
    plan = make_plan(source.info, source.layout, [1], {}, tmp_path)
    token = CancellationToken()
    store = SavedAudioStore.create(plan, tmp_path)
    saved = store.reading(ReadPass.COPY, 1)
    saved.save(SectorAddress(0), PCM[:2352], token, unresolved=(_range(0, 588),))
    capture = RepairCapture(tmp_path, _range(0, 588), folder="initial")
    capture.write(PcmBlock(SampleFramePosition(0), PCM[:2352], observed))
    audio = capture.finish(token)
    assert audio is not None
    reading = CollectedRead(
        track=1,
        recovery=RecoveryReport(),
        duration_seconds=1.25,
        read_commands=17,
        nonfresh_commands=3,
        files=(),
    )
    candidate = CandidateAudio(
        source=audio,
        uncertain=(_range(0, 588),),
        erasures=(),
        warnings=("Original warning",),
        reads=(reading,),
    )
    destination = tmp_path / "refined"
    destination.mkdir()
    records = []

    def progress(_message: str) -> None:
        if cancelled:
            token.cancel()

    if cancelled:
        with pytest.raises(JobCancelled):
            refine_candidates(
                plan, candidate, store, destination, token, progress, records.append
            )
        assert not (destination / "candidate").exists()
    else:
        refined = refine_candidates(
            plan, candidate, store, destination, token, progress, records.append
        )
        assert refined.source.sha256 == candidate.source.sha256
        assert refined.source.missing_ranges == candidate.source.missing_ranges
        assert refined.uncertain == candidate.uncertain
        assert refined.reads == candidate.reads
        assert refined.warnings == candidate.warnings
    assert audio.path.read_bytes() == PCM[:2352]
    assert records == []
