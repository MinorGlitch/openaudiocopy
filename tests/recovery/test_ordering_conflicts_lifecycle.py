"""Ordering evidence survives publication, retries, offsets and verification."""

import json
from dataclasses import replace
from pathlib import Path

import pytest
from core.test_accuraterip_extraction import RESPONSE, TOTAL, disc, pcm
from core.test_secure_reader import LOW, PCM
from recovery.jobs import recover_job, start_job
from recovery.test_database import flagged
from recovery.test_saved_portions import _part, _range, _store

from openaudiocopy.application.extraction import extraction_service
from openaudiocopy.application.recovery import portions
from openaudiocopy.application.recovery.candidates import _previous_conflicts
from openaudiocopy.application.recovery.results import combine_attempts
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.conflicts import MAX_CONFLICT_RANGES, ReadConflicts
from openaudiocopy.core.extraction.saved_audio import ReadWork, UnresolvedRead
from openaudiocopy.core.extraction.secure.alignment import Anchor, Candidate
from openaudiocopy.core.extraction.secure.reconstruction import Reconstruction
from openaudiocopy.core.jobs.model import (
    JobPhase,
    JobResult,
    PassResult,
    PassStatus,
    TrackResult,
)
from openaudiocopy.core.models.audio import MissingSamples
from openaudiocopy.core.models.database_recovery import CollectedRead, DatabaseRecovery
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.recovery import ReadMode, RecoveryReport
from openaudiocopy.core.models.units import (
    SampleFrameOffset,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.outputs.report import result_text
from openaudiocopy.persistence.records import RecordCodec


def _collected(report: RecoveryReport) -> CollectedRead:
    return CollectedRead(
        track=1,
        recovery=report,
        duration_seconds=0,
        read_commands=0,
        nonfresh_commands=0,
        files=(),
    )


def test_order_history_compacts_separately_and_survives_serialization() -> None:
    history = ReadConflicts()
    history.include(
        tuple(_range(i * 3, i * 3 + 1) for i in range(MAX_CONFLICT_RANGES + 1))
    )
    values = (_range(20000, 20001),)
    report = history.add_to(
        RecoveryReport(conflicting_read_ranges=values), ordering=True
    )
    codec = RecordCodec(RecoveryReport)
    restored = codec.decode(codec.encode(report), RecoveryReport)

    assert restored.conflicting_order_ranges == (
        _range(0, MAX_CONFLICT_RANGES * 3 + 1),
    )
    assert restored.conflicting_order_ranges_compacted
    assert restored.conflicting_read_ranges == values
    assert not restored.conflicting_ranges_compacted


@pytest.mark.parametrize(
    "missing", ["conflicting_order_ranges", "conflicting_order_ranges_compacted"]
)
def test_order_history_fields_are_required_in_saved_records(missing: str) -> None:
    codec = RecordCodec(RecoveryReport)
    document = json.loads(codec.encode(RecoveryReport()))
    del document["fields"][missing]
    with pytest.raises(ValueError, match="Invalid saved record"):
        codec.decode(json.dumps(document), RecoveryReport)


def test_resume_keeps_copy_and_failed_collection_order_history_separate_from_test() -> (
    None
):
    test = PassResult(
        ReadPass.TEST,
        PassStatus.COMPLETE,
        recovery=RecoveryReport(conflicting_order_ranges=(_range(5, 6),)),
    )
    copy = PassResult(
        ReadPass.COPY,
        PassStatus.FAILED,
        recovery=RecoveryReport(
            conflicting_read_ranges=(_range(10, 11),),
            conflicting_order_ranges=(_range(20, 30),),
            conflicting_order_ranges_compacted=True,
        ),
    )
    previous = JobResult(
        job_id="ordering-history",
        phase=JobPhase.FAILED,
        virtual_source=True,
        tracks=(TrackResult(1, "", passes=(test, copy)),),
        directory=None,
        database_recovery=(
            DatabaseRecovery(
                "Failed",
                "No independent coverage",
                reads=(
                    _collected(
                        RecoveryReport(conflicting_order_ranges=(_range(40, 41),))
                    ),
                ),
            ),
        ),
    )
    current = replace(
        previous,
        tracks=(
            TrackResult(
                1, "", passes=(PassResult(ReadPass.COPY, PassStatus.COMPLETE),)
            ),
        ),
        database_recovery=(),
    )
    codec = RecordCodec(JobResult)
    previous = codec.decode(codec.encode(previous), JobResult)
    combined = combine_attempts(previous, current)
    copied = combined.tracks[0].pass_result(ReadPass.COPY)
    assert copied is not None
    assert copied.recovery.conflicting_order_ranges == (_range(20, 30), _range(40, 41))
    assert copied.recovery.conflicting_order_ranges_compacted
    assert copied.recovery.conflicting_read_ranges == (_range(10, 11),)
    assert combined.tracks[0].pass_result(ReadPass.TEST) == test
    assert (
        tuple(_previous_conflicts(previous, 1, ordering=True).ranges)
        == copied.recovery.conflicting_order_ranges
    )
    report = result_text(combined)
    assert "Copy: Drive reads gave conflicting sample-order evidence." in report
    assert "Copy: Recovery selected between conflicting drive values." in report


@pytest.mark.parametrize("suffix", [False, True])
def test_candidate_order_evidence_precedes_publication_even_outside_requested_suffix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, suffix: bool
) -> None:
    store, saved = _store(tmp_path)
    cancel = CancellationToken()
    saved.save(SectorAddress(0), PCM[:2352], cancel, unresolved=(_range(0, 588),))
    saved.save_confirmed((_part(500, 501),), cancel)
    observations = []
    for index in range(16):
        data = bytearray(PCM[:2352])
        if index < 8:
            data[500 * 4] ^= 1
        observations.append(
            ReadBlock("disc", SectorAddress(0), bytes(data), index + 1, True)
        )
    saved.save_work(ReadWork(source=_range(0, 588), attempts=16), cancel)
    saved.failed(
        UnresolvedRead(
            source=_range(0, 588),
            attempts=16,
            observations=tuple(observations),
            unresolved=(_range(500, 501),),
            assessed=True,
            recovering=True,
        ),
        cancel,
    )
    check = portions.check_recovery

    def ordering_check(
        observations: list[ReadBlock],
        candidates: list[Candidate],
        wanted: SampleRange,
        anchor: Anchor | None,
        cancel: CancellationToken,
        *,
        align_reads: bool,
        inherited_reads: int,
        prepare_candidate: bool,
        subdivision_reads: tuple[int, ...],
        rejected_originals: int,
        position_disputed: bool,
    ) -> Reconstruction:
        result = check(
            observations,
            candidates,
            wanted,
            anchor,
            cancel,
            align_reads=align_reads,
            inherited_reads=inherited_reads,
            prepare_candidate=prepare_candidate,
            subdivision_reads=subdivision_reads,
            rejected_originals=rejected_originals,
            position_disputed=position_disputed,
        )
        return replace(
            result,
            agreement=replace(result.agreement, ordering_conflicts=(_range(100, 101),)),
        )

    monkeypatch.setattr(portions, "check_recovery", ordering_check)
    recorded = []

    def interrupt() -> None:
        assert recorded == [(_range(100, 101),)]
        raise OSError("Interrupted publication")

    store.changed = interrupt
    block = store.snapshot().blocks[0]
    wanted = _range(400 if suffix else 0, 588)
    with pytest.raises(OSError, match="Interrupted publication"):
        portions.candidate_portions(
            saved,
            block,
            wanted,
            PCM[wanted.start * 4 : wanted.end * 4],
            cancel,
            media_id="disc",
            align=False,
            record_conflicts=lambda _: None,
            record_ordering_conflicts=recorded.append,
        )


@pytest.mark.parametrize("correction", [-113, 0, 113])
@pytest.mark.parametrize("frame", [1000, 4000])
def test_database_coverage_checks_order_disputes_after_fixed_offset_and_restart(
    tmp_path: Path, correction: int, frame: int
) -> None:
    source = flagged(
        disc(correction), pcm(-correction, TOTAL - correction), 6500 + correction
    )
    database = tmp_path / "accuraterip.bin"
    database.write_bytes(RESPONSE)
    plan = make_plan(
        source.info,
        source.layout,
        [1, 2, 3],
        {},
        tmp_path,
        ExtractionSettings(
            read_sectors=SectorCount(32),
            read_mode=ReadMode.SECURE,
            read_offset_frames=SampleFrameOffset(correction),
            missing_samples=MissingSamples.PAD_SILENCE,
            secure=replace(LOW, use_c2=True),
        ),
        accuraterip_file=database,
    )
    previous = start_job(plan, source, CancellationToken())
    assert previous.phase == JobPhase.FAILED
    previous = replace(
        previous,
        database_recovery=(
            DatabaseRecovery(
                "Failed",
                "Interrupted earlier collection",
                reads=(
                    _collected(
                        RecoveryReport(
                            conflicting_order_ranges=(
                                _range(frame + correction, frame + correction + 1),
                            )
                        )
                    ),
                ),
            ),
        ),
    )
    codec = RecordCodec(JobResult)
    for _ in range(1 if frame == 4000 else 2):
        previous = codec.decode(codec.encode(previous), JobResult)
        with extraction_service(plan) as tasks:
            task = tasks.store.load(plan.job_id)
            tasks.store.save(replace(task, current=previous, result=previous))
        previous = recover_job(
            plan,
            source,
            CancellationToken(),
            lambda _: None,
            accuraterip=None,
            ctdb=None,
            mode=FetchMode.OFFLINE,
        ).result
        recovery = previous.database_recovery[-1]
        assert _range(frame, frame + 1) in recovery.uncertain
        assert recovery.completed == (frame == 4000)
        assert any(
            _range(frame + correction, frame + correction + 1)
            in read.recovery.conflicting_order_ranges
            for read in recovery.reads
        )
        if not recovery.completed:
            assert not previous.outputs
