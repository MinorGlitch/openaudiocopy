"""Peak coverage belongs to each measured file and read pass."""

from dataclasses import replace
from pathlib import Path

import pytest
from core.test_selected_extraction import indexed_drive

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, JobResult
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.audio import MissingSamples
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.recovery import RecoveryReport, RecoveryStatus
from openaudiocopy.core.models.units import (
    SampleFrameOffset,
    SampleFramePosition,
    SampleRange,
)
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.outputs.logfile import read_report
from openaudiocopy.outputs.report_processing import peak_lines

WARNING = "Peak measured from delivered audio; source coverage is incomplete"


def extract_indices(tmp_path: Path, correction: int) -> JobResult:
    drive = indexed_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(
            use_accuraterip=False,
            read_offset_frames=SampleFrameOffset(correction),
            missing_samples=MissingSamples.PAD_SILENCE,
        ),
        output_mode=OutputMode.INDICES,
        operation=ExtractionOperation.TEST_COPY,
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    return result


@pytest.mark.parametrize("correction", [-47, 47])
def test_index_log_warns_only_for_the_file_with_padding(
    tmp_path: Path, correction: int
) -> None:
    result = extract_indices(tmp_path, correction)
    affected = (1, 0) if correction < 0 else (2, 2)
    assert result.log_path is not None
    sections = [
        section
        for section in read_report(result.log_path).split("\nTrack ")[1:]
        if ", Index" in section.splitlines()[0]
    ]
    assert len(sections) == 6  # One summary per index file, both pass errors retained.

    for section in sections:
        heading = section.splitlines()[0].replace(", Index", "").split()
        identity = tuple(map(int, heading))
        assert "Peak level" in section
        assert (WARNING in section) == (identity == affected)
        assert ("Unavailable audio was replaced with silence" in section) == (
            identity == affected
        )


@pytest.mark.parametrize("correction", [-47, 47])
@pytest.mark.parametrize("relative_frame", [-1, 0])
def test_peak_coverage_maps_secure_error_positions_through_the_offset(
    tmp_path: Path, correction: int, relative_frame: int
) -> None:
    result = extract_indices(tmp_path, correction)
    # One frame immediately before/after INDEX 01, in raw drive coordinates.
    position = 2 * 588 + correction + relative_frame
    recovery = RecoveryReport(
        status=RecoveryStatus.UNRESOLVED,
        unresolved_ranges=(
            SampleRange(
                SampleFramePosition(position), SampleFramePosition(position + 1)
            ),
        ),
    )
    track = result.tracks[0]
    copy = track.pass_result(ReadPass.COPY)
    assert copy is not None
    reported = replace(
        result,
        tracks=(
            replace(
                track, passes=(replace(copy, missing_ranges=(), recovery=recovery),)
            ),
        ),
    )
    affected_index = 0 if relative_frame < 0 else 1

    for read in result.file_passes:
        if read.kind != ReadPass.COPY or read.file.spans[0].track_number != 1:
            continue
        text = "\n".join(peak_lines(reported, (read,)))
        assert (WARNING in text) == (read.file.index_number == affected_index)


def test_peak_coverage_uses_the_same_pass_as_the_measurement(tmp_path: Path) -> None:
    result = extract_indices(tmp_path, 0)
    track = result.tracks[0]
    test = track.pass_result(ReadPass.TEST)
    copy = track.pass_result(ReadPass.COPY)
    assert test is not None and copy is not None
    test = replace(
        test,
        missing_ranges=(SampleRange(SampleFramePosition(0), SampleFramePosition(1)),),
    )
    reported = replace(result, tracks=(replace(track, passes=(test, copy)),))
    measured = tuple(
        read
        for read in result.file_passes
        if read.file.spans[0].track_number == 1 and read.file.index_number == 0
    )
    assert len(measured) == 2
    assert WARNING not in "\n".join(peak_lines(reported, measured))
    assert WARNING in "\n".join(
        peak_lines(
            replace(reported, operation=ExtractionOperation.TEST),
            tuple(r for r in measured if r.kind == ReadPass.TEST),
        )
    )
