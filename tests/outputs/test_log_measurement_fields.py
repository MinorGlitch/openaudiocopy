"""Log fields use actual settings and measured file/pass data."""

import time
from dataclasses import replace
from pathlib import Path

import pytest
from support.outputs import image_drive

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobResult, PassStatus
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.encoding import EncoderConfiguration, OutputPreset
from openaudiocopy.core.models.measurements import ExtractionMeasurements
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.recovery import ReadMode
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.outputs.report_header import header_lines
from openaudiocopy.outputs.report_metrics import measurement_lines


@pytest.fixture
def result(tmp_path: Path) -> JobResult:
    drive = image_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False),
        operation=ExtractionOperation.TEST_COPY,
    )
    return ExtractionJob(plan, drive, CancellationToken()).run()


def test_timestamp_is_local_and_test_header_is_explicit(
    result: JobResult,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if not hasattr(time, "tzset"):
        pytest.skip("Timezone override requires tzset")
    assert result.details is not None
    with monkeypatch.context() as context:
        context.setenv("TZ", "Europe/Sofia")
        time.tzset()
        job = replace(
            result,
            operation=ExtractionOperation.TEST,
            details=replace(
                result.details,
                started_at="2026-01-14T10:00:00+00:00",
                finished_at="2026-01-14T10:03:00+00:00",
            ),
        )
        text = "\n".join(header_lines(job))
    time.tzset()
    assert "2026, 12:03" in text
    assert "Performing a test extraction only" in text


@pytest.mark.parametrize("align, expected", [(True, "No"), (False, "Yes")])
def test_header_describes_reading_configuration(
    result: JobResult,
    align: bool,
    expected: str,
) -> None:
    assert result.details is not None
    settings = result.details.settings
    settings = replace(
        settings,
        read_mode=ReadMode.SECURE,
        secure=replace(settings.secure, align_reads=align),
    )
    job = replace(result, details=replace(result.details, settings=settings))
    fields = {
        label.strip(): value.strip()
        for line in header_lines(job)
        if ":" in line
        for label, value in [line.split(":", 1)]
    }
    assert fields["Utilize accurate stream"] == expected
    assert fields["Overread into Lead-In and Lead-Out"] == "No"


def test_encoder_identity_and_options_do_not_depend_on_preset_name(
    result: JobResult,
) -> None:
    assert result.details is not None
    preset = OutputPreset(name="My archive")
    identity = EncoderConfiguration(
        preset=preset.identifier,
        executable="/custom/bin/flac",
        version="flac 1.5.0",
        options=("--verify", "-8"),
    )
    job = replace(
        result,
        details=replace(
            result.details,
            presets=(preset,),
            encoder_configurations=(identity,),
        ),
    )
    text = "\n".join(header_lines(job))
    assert "Command line compressor         : flac" in text
    assert "/custom/bin" not in text
    assert "Compressor version              : flac 1.5.0" in text
    assert "Additional command line options : --verify -8" in text


def test_metrics_select_copy_and_keep_quality_distinct_from_coverage(
    result: JobResult,
) -> None:
    assert result.details is not None
    test, copy = result.file_passes[:2]
    assert test.kind.value == "Test" and copy.kind.value == "Copy"
    test = replace(test, measurements=ExtractionMeasurements(read_seconds=100))
    copy = replace(
        copy,
        measurements=ExtractionMeasurements(
            read_seconds=copy.file.frames / 44100 / 2.5,
            baseline_sectors=20,
            requested_sectors=21,
        ),
    )
    details = replace(
        result.details,
        settings=replace(
            result.details.settings,
            read_mode=ReadMode.SECURE,
        ),
    )
    job = replace(result, details=details)
    assert measurement_lines(job, (test, copy)) == [
        "     Extraction speed 2.5 X",
        "     Track quality 95.2 %",
    ]
    image = replace(job, details=replace(details, output_mode=OutputMode.IMAGE))
    assert measurement_lines(image, (test, copy))[-1] == "     Range quality 95.2 %"

    track = job.tracks[0]
    read = track.passes[-1]
    missing = SampleRange(
        copy.file.spans[0].source.start,
        SampleFramePosition(copy.file.spans[0].source.start + 1),
    )
    padded = replace(
        job,
        tracks=(
            replace(
                track,
                passes=(
                    replace(
                        read,
                        missing_ranges=(missing,),
                    ),
                ),
            ),
            *job.tracks[1:],
        ),
    )
    assert measurement_lines(padded, (test, copy)) == ["     Extraction speed 2.5 X"]
    assert measurement_lines(job, (test,)) == []
    assert measurement_lines(job, (test, replace(copy, status=PassStatus.FAILED))) == []


def test_unmeasured_time_and_burst_work_do_not_invent_metrics(
    result: JobResult,
) -> None:
    copy = result.file_passes[1]
    copy = replace(
        copy,
        measurements=ExtractionMeasurements(
            baseline_sectors=20,
            requested_sectors=20,
        ),
    )
    assert measurement_lines(result, (copy,)) == []
