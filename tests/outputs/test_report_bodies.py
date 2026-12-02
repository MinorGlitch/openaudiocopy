"""Expected report bodies for extraction and failure outcomes."""

from dataclasses import replace
from pathlib import Path

import pytest
from support.eac_log import DIGEST, DIRECTORY, FILENAME, reference_job

from openaudiocopy.core.models.measurements import ExtractionMeasurements
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.output import (
    OutputMode,
)
from openaudiocopy.core.models.recovery import ReadMode
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
)
from openaudiocopy.core.models.verification import (
    VerificationResult,
    VerificationStatus,
)
from openaudiocopy.outputs.report import result_text

FIXTURES = Path(__file__).with_name("fixtures") / "eac_log_reference"


CASES = (
    ("track-copy", OutputMode.TRACKS, ExtractionOperation.COPY, "complete"),
    ("track-test", OutputMode.TRACKS, ExtractionOperation.TEST, "complete"),
    ("track-test-copy", OutputMode.TRACKS, ExtractionOperation.TEST_COPY, "complete"),
    ("image-test-copy", OutputMode.IMAGE, ExtractionOperation.TEST_COPY, "complete"),
    ("range-copy", OutputMode.RANGE, ExtractionOperation.COPY, "complete"),
    ("index-test-copy", OutputMode.INDICES, ExtractionOperation.TEST_COPY, "complete"),
    (
        "track-output-failure",
        OutputMode.TRACKS,
        ExtractionOperation.TEST_COPY,
        "output_failure",
    ),
    ("range-cancelled", OutputMode.RANGE, ExtractionOperation.TEST_COPY, "cancelled"),
    (
        "index-cancelled",
        OutputMode.INDICES,
        ExtractionOperation.TEST_COPY,
        "cancelled",
    ),
)


@pytest.mark.parametrize(("fixture", "mode", "operation", "outcome"), CASES)
def test_complete_body_matches_expected_report(
    fixture: str,
    mode: OutputMode,
    operation: ExtractionOperation,
    outcome: str,
) -> None:
    result = reference_job(mode, operation, outcome)
    text = result_text(result)
    start = (
        "Range status and errors"
        if mode in (OutputMode.IMAGE, OutputMode.RANGE)
        else "Track  1"
    )
    body = text[text.index(start) :]

    assert DIGEST.crc32 == "BD98EE7C"
    expected = (FIXTURES / f"{fixture}.txt").read_text()
    expected = expected.replace(
        "/reference/01 - Reference.wav", str(DIRECTORY / FILENAME)
    )
    assert body == expected
    assert text.startswith("OpenAudioCopy 0.1.0\n")
    assert ("Performing a test extraction only" in text) == (
        operation == ExtractionOperation.TEST
    )
    assert result.details is not None and not result.details.report_checksum
    assert "Log checksum" not in text


@pytest.mark.parametrize(
    "mode", (OutputMode.TRACKS, OutputMode.IMAGE, OutputMode.INDICES)
)
def test_absent_measurements_are_never_fabricated(mode: OutputMode) -> None:
    result = reference_job(mode, ExtractionOperation.COPY)
    result = replace(
        result,
        file_passes=tuple(
            replace(read, measurements=ExtractionMeasurements())
            for read in result.file_passes
        ),
    )
    text = result_text(result)

    assert "Extraction speed" not in text
    assert "99.9 X" not in text
    assert "Track quality" not in text and "Range quality" not in text


def test_burst_omits_quality_even_if_result_contains_effort() -> None:
    result = reference_job(OutputMode.TRACKS, ExtractionOperation.COPY)
    assert result.details is not None
    result = replace(
        result,
        details=replace(
            result.details,
            settings=replace(result.details.settings, read_mode=ReadMode.SEQUENTIAL),
        ),
    )
    text = result_text(result)

    assert "Extraction speed 4.0 X" in text
    assert "Track quality" not in text


def test_missing_samples_suppress_quality_without_hiding_measured_speed() -> None:
    result = reference_job(OutputMode.TRACKS, ExtractionOperation.COPY)
    track = result.tracks[0]
    read = replace(
        track.passes[0],
        missing_ranges=(SampleRange(SampleFramePosition(0), SampleFramePosition(47)),),
        accuraterip=VerificationResult(
            status=VerificationStatus.INCOMPLETE,
            coverage_complete=False,
        ),
    )
    result = replace(result, tracks=(replace(track, passes=(read,)),))
    text = result_text(result)

    body, _, native = text.partition("\n---- OpenAudioCopy\n")
    assert "Extraction speed 4.0 X" in body
    assert "Track quality" not in body
    assert "     Track not fully ripped for AccurateRip lookup" in body
    assert "All tracks accurately ripped" not in body
    assert "source coverage is incomplete" in native
    assert "source coverage is incomplete" not in body


def test_compatibility_mode_leaves_out_the_openaudiocopy_section() -> None:
    result = reference_job(
        OutputMode.TRACKS, ExtractionOperation.TEST_COPY, "output_failure"
    )
    assert result.details is not None
    compatible = replace(
        result, details=replace(result.details, eac_log_compatibility=True)
    )
    normal_text = result_text(result)
    compatible_text = result_text(compatible)

    assert "\n---- OpenAudioCopy\n" in normal_text
    assert "---- OpenAudioCopy" not in compatible_text
    assert compatible_text.endswith("\nEnd of status report\n")
    assert "     File write error\n" in compatible_text
    assert "There were errors" in compatible_text
    body = normal_text.partition("\n---- OpenAudioCopy\n")[0]
    assert body.splitlines()[3:] == compatible_text.splitlines()[3:]
