"""Observers cannot restart extraction or publish an unfinished audio batch."""

from pathlib import Path

import pytest
from core.test_test_copy import drive_for_test
from extraction_jobs import start_job

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import (
    TERMINAL_PHASES,
    JobPhase,
    JobProgress,
    PassStatus,
)
from openaudiocopy.core.jobs.progress import ExtractionProgress
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.units import SectorCount
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import FaultKind, ReadFault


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

    result = start_job(plan, source, token, observed)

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
    result = start_job(plan, source, CancellationToken(), events.append)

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
