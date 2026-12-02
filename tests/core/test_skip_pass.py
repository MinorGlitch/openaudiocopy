"""Skipping ends one pass; cancellation ends the job and publication stays atomic."""

from pathlib import Path

import pytest
from support.builders import plan_for
from support.copy_passes import drive_for_test
from support.ctdb_repair import drive, response

from openaudiocopy.core.control import JobCancelled
from openaudiocopy.core.jobs.control import ExtractionControl, TrackSkipped
from openaudiocopy.core.jobs.model import (
    JobPhase,
    JobProgress,
    PassComparison,
    PassStatus,
    TrackStatus,
)
from openaudiocopy.core.jobs.progress import ExtractionProgress
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.units import SectorCount
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.outputs.report import result_text


@pytest.mark.parametrize(
    "operation,kind,encoded",
    [
        (operation, kind, encoded)
        for operation in ExtractionOperation
        for kind in operation.passes
        for encoded in (False, True)
        if not encoded or operation.writes_audio
    ],
)
def test_skip_keeps_other_passes_and_tracks(
    tmp_path: Path, operation: ExtractionOperation, kind: ReadPass, encoded: bool
) -> None:
    source = drive_for_test()
    plan = make_plan(
        source.info,
        source.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False, read_sectors=SectorCount(1)),
        operation=operation,
        encodings=(OutputPreset(),) if encoded else (),
    )
    control = ExtractionControl()
    requested = False

    def skip(event: JobProgress) -> None:
        nonlocal requested
        phase = JobPhase.TESTING if kind == ReadPass.TEST else JobPhase.READING
        if not requested and event.track_number == 1 and event.phase == phase:
            requested = control.skip_track((1, kind))

    result = ExtractionJob(plan, source, control, ExtractionProgress(plan, skip)).run()
    assert requested and result.phase == JobPhase.COMPLETED, result.failure
    first, second = result.tracks
    read = first.pass_result(kind)
    assert read is not None and read.status == PassStatus.SKIPPED
    assert read.digest is None and not read.checksums
    assert all(p.status == PassStatus.COMPLETE for p in second.passes)
    text = result_text(result)
    assert result.warnings
    # EAC's stop snapshot is replaced by the copy that follows a skipped test,
    # so only a skipped item that was not written counts as an error.
    if operation == ExtractionOperation.TEST_COPY and kind == ReadPass.TEST:
        assert "Test pass: Skipped" in text and "No errors occurred" in text
    else:
        assert "     Copy aborted\n" in text and "There were errors" in text
    assert not list(tmp_path.rglob("*.pcm"))
    if operation == ExtractionOperation.TEST_COPY:
        assert first.comparison == PassComparison.INCOMPLETE
        other = ReadPass.COPY if kind == ReadPass.TEST else ReadPass.TEST
        other_read = first.pass_result(other)
        assert other_read is not None and other_read.status == PassStatus.COMPLETE
    if operation.writes_audio:
        numbers = {
            number for output in result.outputs for number in output.track_numbers
        }
        assert numbers == ({2} if kind == ReadPass.COPY else {1, 2})
    else:
        assert not result.outputs and first.status == TrackStatus.SKIPPED


@pytest.mark.parametrize("kind", list(ReadPass))
def test_skipped_whole_disc_results_cannot_verify_or_repair(
    tmp_path: Path, kind: ReadPass
) -> None:
    source = drive()
    database = tmp_path / "ctdb.xml"
    database.write_bytes(response())
    plan = make_plan(
        source.info,
        source.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(
            use_accuraterip=False, use_ctdb=True, allow_ctdb_repair=True
        ),
        operation=ExtractionOperation.TEST_COPY,
        ctdb_file=database,
    )
    control = ExtractionControl()

    def skip(event: JobProgress) -> None:
        phase = JobPhase.TESTING if kind == ReadPass.TEST else JobPhase.READING
        if event.track_number == 1 and event.phase == phase:
            control.skip_track((1, kind))

    result = ExtractionJob(plan, source, control, ExtractionProgress(plan, skip)).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    skipped = next(p for p in result.ctdb if p.kind == kind)
    assert skipped.status == VerificationStatus.INCOMPLETE
    assert skipped.crc32 is None and not skipped.matches
    if kind == ReadPass.COPY:
        assert result.repair_audio is None
    else:
        assert result.repair_audio is not None
        result.repair_audio.path.unlink()


def test_skip_does_not_publish_a_cue_referencing_missing_audio(tmp_path: Path) -> None:
    source = drive_for_test()
    plan = make_plan(source.info, source.layout, [1, 2], {}, tmp_path, create_cue=True)
    control = ExtractionControl()

    def skip(event: JobProgress) -> None:
        if event.track_number == 1 and event.phase == JobPhase.READING:
            control.skip_track((1, ReadPass.COPY))

    result = ExtractionJob(plan, source, control, ExtractionProgress(plan, skip)).run()
    assert result.phase == JobPhase.COMPLETED
    assert len(result.outputs) == 1 and not result.cue_sheets
    assert any("CUE sheet" in warning for warning in result.warnings)


def test_image_reads_cannot_be_partially_skipped(tmp_path: Path) -> None:
    source = drive_for_test()
    plan = make_plan(
        source.info, source.layout, [1, 2], {}, tmp_path, output_mode=OutputMode.IMAGE
    )
    control = ExtractionControl()
    accepted: list[bool] = []

    def skip(event: JobProgress) -> None:
        if event.phase == JobPhase.READING:
            accepted.append(control.skip_track())

    result = ExtractionJob(plan, source, control, ExtractionProgress(plan, skip)).run()
    assert result.phase == JobPhase.COMPLETED and len(result.outputs) == 1
    assert accepted and not any(accepted)


def test_skip_cannot_target_a_later_pass_and_cancel_takes_precedence() -> None:
    control = ExtractionControl()
    assert not control.skip_track()
    with control.track_pass(2, ReadPass.COPY):
        assert not control.skip_track((1, ReadPass.COPY))
        assert not control.skip_track((2, ReadPass.TEST))
        control.check()
    with pytest.raises(TrackSkipped), control.track_pass(2, ReadPass.COPY):
        assert control.skip_track((2, ReadPass.COPY))
        control.wait(10)
    control.check()
    with pytest.raises(JobCancelled), control.track_pass(2, ReadPass.COPY):
        control.skip_track()
        control.cancel()
        control.check()


def test_skip_at_final_read_progress_still_discards_the_pass(tmp_path: Path) -> None:
    source = drive_for_test()
    plan = plan_for(source, [1, 2], tmp_path)
    control = ExtractionControl()
    requested = False
    completed_reads = []

    def skip(event: JobProgress) -> None:
        nonlocal requested
        if event.track_result is not None:
            completed_reads.append(event.track_result)
        if (
            not requested
            and event.track_number == 1
            and event.phase == JobPhase.READING
            and event.track_done == event.track_total
        ):
            requested = control.skip_track((1, ReadPass.COPY))

    result = ExtractionJob(plan, source, control, ExtractionProgress(plan, skip)).run()
    assert requested and result.phase == JobPhase.COMPLETED
    assert result.tracks[0].status == TrackStatus.SKIPPED
    assert result.tracks[0].digest is None
    assert result.tracks[0].accuraterip.status == VerificationStatus.NOT_RUN
    first_reads = [track for track in completed_reads if track.number == 1]
    assert len(first_reads) == 1
    assert first_reads[0].passes[0].status == PassStatus.SKIPPED
    assert first_reads[0].digest is None
    assert [output.track_numbers for output in result.outputs] == [(2,)]
