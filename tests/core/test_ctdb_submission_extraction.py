"""A finished rip offers its Copy pass to CTDB, as EAC's CTDB plugin does."""

from pathlib import Path

from support.builders import plan_for
from support.ctdb import drive, snapshot
from support.extraction_jobs import run_extraction, saved_manifest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.core.verification.ctdb.disc import disc_geometry
from openaudiocopy.core.verification.ctdb.model import CTDBSnapshot
from openaudiocopy.core.verification.ctdb.submission import (
    SubmissionRequest,
    SubmissionResult,
    SubmissionState,
)
from openaudiocopy.core.verification.lookup import LookupStatus
from openaudiocopy.devices.virtual import VirtualDrive
from openaudiocopy.outputs.logfile import read_report


class RecordingSubmitter:
    def __init__(self, result: SubmissionResult) -> None:
        self.result = result
        self.requests: list[SubmissionRequest] = []

    def __call__(
        self, request: SubmissionRequest, cancel: CancellationToken
    ) -> SubmissionResult:
        self.requests.append(request)
        return self.result


def absent(source: VirtualDrive) -> CTDBSnapshot:
    return CTDBSnapshot(
        disc_geometry(source.layout), LookupStatus.ABSENT, "Disc absent"
    )


def test_a_whole_disc_copy_is_offered_and_the_log_shows_the_answer(
    tmp_path: Path,
) -> None:
    source = drive()
    plan = plan_for(source, [1, 2], tmp_path, ExtractionSettings(use_ctdb=True))
    submitter = RecordingSubmitter(
        SubmissionResult(SubmissionState.SENT, "TOCID has been submitted")
    )

    result = run_extraction(
        plan,
        source,
        CancellationToken(),
        ctdb=absent(source),
        ctdb_submitter=submitter,
    )

    assert result.phase == JobPhase.COMPLETED, result.failure
    (request,) = submitter.requests
    (planned,) = request.planned
    assert planned.confirm_entry is None and planned.read.toc == "0:20:83"
    # No AccurateRip match: the plugin's confidence is the worst match plus one.
    assert request.confidence == 1
    assert len(request.recovery(0, 16)) == 11760 * 16 * 2
    assert result.ctdb_submission == submitter.result
    assert result.log_path is not None
    log = read_report(result.log_path)
    assert "Submit result: TOCID has been submitted" in log
    manifest = saved_manifest(result)
    assert manifest["result"]["ctdb_submission"] == {
        "state": "Sent",
        "message": "TOCID has been submitted",
    }


def test_a_matching_rip_confirms_the_entry(tmp_path: Path) -> None:
    source = drive()
    plan = plan_for(source, [1, 2], tmp_path, ExtractionSettings(use_ctdb=True))
    submitter = RecordingSubmitter(
        SubmissionResult(SubmissionState.SENT, "TOCID has been confirmed")
    )

    run_extraction(
        plan,
        source,
        CancellationToken(),
        ctdb=snapshot(source),
        ctdb_submitter=submitter,
    )

    (request,) = submitter.requests
    assert [p.confirm_entry for p in request.planned] == [42]
    assert request.newest_entry == 42


def test_matching_test_and_copy_passes_score_full_quality(tmp_path: Path) -> None:
    source = drive()
    plan = make_plan(
        source.info,
        source.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(use_ctdb=True),
        operation=ExtractionOperation.TEST_COPY,
    )
    submitter = RecordingSubmitter(SubmissionResult(SubmissionState.SENT, "ok"))

    run_extraction(
        plan,
        source,
        CancellationToken(),
        ctdb=absent(source),
        ctdb_submitter=submitter,
    )

    (request,) = submitter.requests
    assert request.quality == 100


def test_part_of_a_disc_is_never_offered(tmp_path: Path) -> None:
    source = drive()
    plan = plan_for(source, [2], tmp_path, ExtractionSettings(use_ctdb=True))
    submitter = RecordingSubmitter(SubmissionResult(SubmissionState.SENT, "unused"))

    result = run_extraction(
        plan,
        source,
        CancellationToken(),
        ctdb=absent(source),
        ctdb_submitter=submitter,
    )

    assert submitter.requests == []
    assert result.ctdb_submission is None


def test_an_unsent_rip_is_a_native_note_not_a_plugin_line(tmp_path: Path) -> None:
    source = drive()
    plan = plan_for(source, [1, 2], tmp_path, ExtractionSettings(use_ctdb=True))
    submitter = RecordingSubmitter(
        SubmissionResult(SubmissionState.DECLINED, "You chose not to send this rip")
    )

    result = run_extraction(
        plan,
        source,
        CancellationToken(),
        ctdb=absent(source),
        ctdb_submitter=submitter,
    )

    assert result.log_path is not None
    log = read_report(result.log_path)
    assert "Submit result:" not in log
    assert "Not sent (declined): You chose not to send this rip" in log


def test_a_failing_submitter_never_fails_the_rip(tmp_path: Path) -> None:
    source = drive()
    plan = plan_for(source, [1, 2], tmp_path, ExtractionSettings(use_ctdb=True))

    def broken(
        _request: SubmissionRequest, _cancel: CancellationToken
    ) -> SubmissionResult:
        raise RuntimeError("unexpected")

    result = run_extraction(
        plan,
        source,
        CancellationToken(),
        ctdb=absent(source),
        ctdb_submitter=broken,
    )

    assert result.phase == JobPhase.COMPLETED
    assert result.ctdb_submission is not None
    assert result.ctdb_submission.state == SubmissionState.FAILED
