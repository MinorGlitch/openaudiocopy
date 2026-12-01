"""One event stream reports settled outcomes without inventing read coverage."""

from collections import Counter
from pathlib import Path

import pytest
from support.copy_passes import drive_for_test
from support.ctdb import drive
from support.extraction_jobs import run_extraction
from support.http import ScriptedTransport

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.control import ExtractionControl
from openaudiocopy.core.jobs.model import (
    TERMINAL_PHASES,
    JobPhase,
    JobProgress,
    PassStatus,
    TrackStatus,
)
from openaudiocopy.core.jobs.progress import ExtractionProgress
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.read_policy import ReadPolicy
from openaudiocopy.core.models.units import SampleFrameCount, SectorCount
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import FaultKind, ReadFault
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.cache import ResponseCache
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.http import Response
from openaudiocopy.external.resources import FetchMode, ResourceClient


@pytest.mark.parametrize("outcome", ["complete", "failed", "cancelled", "skipped"])
def test_pass_result_is_emitted_once_with_settled_status_and_latest_coverage(
    tmp_path: Path, outcome: str
) -> None:
    source = drive_for_test(
        faults=(ReadFault(2, FaultKind.READ_ERROR),) if outcome == "failed" else ()
    )
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(read_sectors=SectorCount(1), use_accuraterip=False),
    )
    control = ExtractionControl()
    events: list[JobProgress] = []

    def observed(event: JobProgress) -> None:
        events.append(event)
        if event.phase == JobPhase.READING and event.track_done == event.track_total:
            if outcome == "cancelled":
                control.cancel()
            elif outcome == "skipped":
                control.skip_track((1, ReadPass.COPY))

    result = run_extraction(plan, source, control, observed, clock=lambda: 0.0)
    assert (
        result.phase
        == {
            "complete": JobPhase.COMPLETED,
            "failed": JobPhase.FAILED,
            "cancelled": JobPhase.CANCELLED,
            "skipped": JobPhase.COMPLETED,
        }[outcome]
    )
    assert [event.sequence for event in events] == list(range(1, len(events) + 1))
    assert [event.phase for event in events if event.phase in TERMINAL_PHASES] == [
        result.phase
    ]
    completion = [event for event in events if event.track_result is not None]
    assert len(completion) == 1
    final = completion[0]
    assert final.track_result is not None
    assert final.track_result.passes == result.tracks[0].passes
    assert (
        final.track_result.status
        == {
            "complete": TrackStatus.EXTRACTED,
            "failed": TrackStatus.FAILED,
            "cancelled": TrackStatus.CANCELLED,
            "skipped": TrackStatus.SKIPPED,
        }[outcome]
    )
    assert final.recovery is None
    if outcome == "failed":
        assert 0 < final.track_done < final.track_total
    else:
        assert final.track_done == final.track_total
    assert bool(result.outputs) == (outcome == "complete")


def test_batch_abort_has_one_result_per_pass_and_no_borrowed_read_coverage(
    tmp_path: Path,
) -> None:
    source = drive_for_test(faults=(ReadFault(5, FaultKind.READ_ERROR),))
    plan = make_plan(
        source.info,
        source.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(
            read_sectors=SectorCount(1),
            use_accuraterip=False,
            policy=ReadPolicy(skip_errors=True),
        ),
        operation=ExtractionOperation.TEST_COPY,
        output_mode=OutputMode.IMAGE,
    )
    events = []
    result = run_extraction(plan, source, ExtractionControl(), events.append)
    assert result.phase == JobPhase.COMPLETED
    completion = [event for event in events if event.track_result is not None]
    assert Counter((event.track_number, event.phase) for event in completion) == {
        (number, phase): 1
        for number in (1, 2)
        for phase in (JobPhase.TESTING, JobPhase.READING)
    }
    for event in completion:
        assert event.track_result is not None
        assert event.track_result.status == TrackStatus.SKIPPED
        assert event.recovery is None
        if event.phase == JobPhase.READING:
            assert event.track_done == 0
        elif event.track_number == 2:
            assert event.track_done == 588
        else:
            assert event.track_done == event.track_total
    assert result.tracks[0].passes[0].status == PassStatus.COMPLETE
    assert not result.outputs
    assert events[-1].work_done == events[-1].work_total


@pytest.mark.parametrize("cancel_lookup", [False, True])
def test_preparation_and_engine_share_sequence_and_one_terminal_event(
    tmp_path: Path, cancel_lookup: bool
) -> None:
    source = drive()
    plan = make_plan(
        source.info,
        source.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=True, use_ctdb=True),
        operation=ExtractionOperation.TEST,
    )
    client = ResourceClient(
        ScriptedTransport(Response(404, b"")), ResponseCache(tmp_path / "cache.sqlite")
    )
    token = CancellationToken()
    events = []

    def observed(event: JobProgress) -> None:
        events.append(event)
        if cancel_lookup and "AccurateRip" in event.message:
            token.cancel()

    result = run_extraction(
        plan,
        source,
        token,
        observed,
        provider=AccurateRipProvider(client),
        mode=FetchMode.ONLINE,
        ctdb_provider=CTDBProvider(client),
    )
    assert result.phase == (JobPhase.CANCELLED if cancel_lookup else JobPhase.COMPLETED)
    assert any("AccurateRip" in event.message for event in events)
    if not cancel_lookup:
        assert any("CUETools" in event.message for event in events)
    assert [event.sequence for event in events] == list(range(1, len(events) + 1))
    assert sum(event.phase in TERMINAL_PHASES for event in events) == 1
    assert events[-1].phase == result.phase


def test_withdrawn_coverage_is_reported_and_terminal_delivery_cannot_reenter(
    tmp_path: Path,
) -> None:
    source = drive_for_test()
    plan = make_plan(source.info, source.layout, [1], {}, tmp_path)
    events = []
    ticks = iter(range(100))
    owner = ExtractionProgress(plan, events.append, clock=lambda: next(ticks))
    owner.begin_batch()
    track = plan.tracks[0]
    owner.begin_read(track)
    owner.reading(track, ReadPass.COPY, SampleFrameCount(100))
    owner.reading(track, ReadPass.COPY, SampleFrameCount(20))
    assert [event.track_done for event in events] == [100, 20]
    assert [event.work_done for event in events] == [100, 20]

    control = CancellationToken()
    control.cancel()
    result = run_extraction(plan, source, control)
    reentrant = []

    def observed(event: JobProgress) -> None:
        reentrant.append(event)
        if event.phase in TERMINAL_PHASES:
            owner.finish(result)

    owner = ExtractionProgress(plan, observed)
    owner.finish(result)
    assert len(reentrant) == 1
    with pytest.raises(RuntimeError, match="already complete"):
        owner.phase(JobPhase.PREPARING, "Too late")


def test_distinct_files_are_not_hidden_by_same_track_phase_throttling(
    tmp_path: Path,
) -> None:
    from support.indexed_disc import indexed_drive

    source = indexed_drive()
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        tmp_path,
        output_mode=OutputMode.INDICES,
    )
    events = []
    owner = ExtractionProgress(plan, events.append, clock=lambda: 0.0)
    first, second = plan.output.files[:2]
    for file in (first, first, second):
        owner.file(JobPhase.WRITING, file, SampleFrameCount(1), plan.tracks[0])
    assert [event.filename for event in events] == [first.filename, second.filename]


@pytest.mark.parametrize("observer", ["raises", "reenters"])
def test_observer_failure_or_job_reentry_cannot_change_extraction(
    tmp_path: Path, observer: str
) -> None:
    source = drive_for_test()
    plan = make_plan(source.info, source.layout, [1], {}, tmp_path)
    events = []

    def observed(event: JobProgress) -> None:
        events.append(event)
        if observer == "raises":
            raise ValueError("Observer failed")
        job.run()

    job = ExtractionJob(
        plan,
        source,
        CancellationToken(),
        ExtractionProgress(plan, observed, clock=lambda: 0.0),
    )
    result = job.run()

    assert result.phase == JobPhase.COMPLETED
    assert len(result.outputs) == 1
    assert result.tracks[0].passes[0].status == PassStatus.COMPLETE
    assert [event.sequence for event in events] == list(range(1, len(events) + 1))
    # The engine finishes acquisition; the application owns terminal delivery.
    assert not any(event.phase in TERMINAL_PHASES for event in events)
    assert sum(event.track_result is not None for event in events) == 1


def test_cancellation_during_settled_batch_results_prevents_output_publication(
    tmp_path: Path,
) -> None:
    source = drive_for_test()
    plan = make_plan(
        source.info,
        source.layout,
        [1, 2],
        {},
        tmp_path,
        output_mode=OutputMode.IMAGE,
    )
    token = CancellationToken()
    events = []

    def observed(event: JobProgress) -> None:
        events.append(event)
        if event.track_result is not None:
            token.cancel()

    result = run_extraction(plan, source, token, observed)

    assert result.phase == JobPhase.CANCELLED
    assert not result.outputs
    assert not list(tmp_path.glob("*.wav"))
    completed = [event for event in events if event.track_result is not None]
    assert [event.track_number for event in completed] == [1, 2]
    for event in completed:
        assert event.track_result is not None
        read = event.track_result.pass_result(ReadPass.COPY)
        assert read is not None and read.status == PassStatus.COMPLETE
        assert event.track_done == event.track_total
    assert [event.phase for event in events if event.phase in TERMINAL_PHASES] == [
        JobPhase.CANCELLED
    ]


def test_batch_failure_reports_each_tracks_own_measured_read_coverage(
    tmp_path: Path,
) -> None:
    source = drive_for_test(faults=(ReadFault(5, FaultKind.READ_ERROR),))
    plan = make_plan(
        source.info,
        source.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(read_sectors=SectorCount(1), use_accuraterip=False),
        output_mode=OutputMode.IMAGE,
    )
    events = []
    result = run_extraction(plan, source, CancellationToken(), events.append)

    assert result.phase == JobPhase.FAILED
    assert not result.outputs
    completed = [event for event in events if event.track_result is not None]
    assert [event.track_number for event in completed] == [1, 2]
    assert completed[0].track_done == completed[0].track_total
    assert completed[1].track_done == 588
    assert completed[1].track_done < completed[1].track_total
    assert completed[0].track_result is not None
    assert completed[1].track_result is not None
    assert completed[0].track_result.passes[0].status == PassStatus.COMPLETE
    assert completed[1].track_result.passes[0].status == PassStatus.FAILED
    assert events[-1].work_done < events[-1].work_total
