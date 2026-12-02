"""Peak coverage belongs to each measured file and read pass."""

from dataclasses import replace
from pathlib import Path

import pytest
from support.extraction_jobs import run_extraction
from support.indexed_disc import indexed_drive

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, JobResult
from openaudiocopy.core.models.audio import MissingSamples
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.units import (
    SampleFrameOffset,
    SampleFramePosition,
    SampleRange,
)
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.outputs.logfile import read_report
from openaudiocopy.outputs.report_processing import peak_lines, peak_notes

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
    result = run_extraction(plan, drive, CancellationToken())
    assert result.phase == JobPhase.COMPLETED, result.failure
    return result


@pytest.mark.parametrize("correction", [-47, 47])
def test_index_log_warns_only_for_the_file_with_padding(
    tmp_path: Path, correction: int
) -> None:
    result = extract_indices(tmp_path, correction)
    affected = (1, 0) if correction < 0 else (2, 2)
    assert result.log_path is not None
    log = read_report(result.log_path)
    body, native = log.split("\n---- OpenAudioCopy\n")
    files = dict.fromkeys(
        (read.file.spans[0].track_number, read.file.index_number)
        for read in result.file_passes
    )
    headings = [line for line in body.splitlines() if ", Index" in line]
    # One EAC block per index file, named by its own index.
    assert headings == [f"Track {track:2d}, Index {index:2d}" for track, index in files]
    assert body.count("Peak level") == len(files)

    # Coverage notes belong to the file whose audio was padded.
    groups = {
        identity(group): group
        for group in native.strip("\n").split("\n\n")
        if ", Index" in group.splitlines()[0]
    }
    assert affected in groups
    for key, group in groups.items():
        assert (WARNING in group) == (key == affected)
        assert ("Unavailable audio was replaced with silence" in group) == (
            key == affected
        )


def identity(section: str) -> tuple[int, int]:
    heading = section.splitlines()[0].replace(", Index", "").split()
    return int(heading[1]), int(heading[2])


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
    assert peak_lines(reported, measured)
    assert not peak_notes(reported, measured)
    assert peak_notes(
        replace(reported, operation=ExtractionOperation.TEST),
        tuple(r for r in measured if r.kind == ReadPass.TEST),
    ) == [WARNING]
