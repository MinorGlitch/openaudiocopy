"""The OpenAudioCopy section of a normal log states each fact once.

The run's warnings and the manifest keep every fact; the log leaves a warning
out when an item's lines already state it, and a CUE sheet's warnings belong
to the run only when the run wrote that sheet.
"""

from dataclasses import replace
from pathlib import Path
from typing import Any

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import (
    JobPhase,
    JobProgress,
    JobResult,
    PassComparison,
)
from openaudiocopy.core.jobs.progress import ExtractionProgress
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.planning.plan import (
    ExtractionPlan,
    ExtractionSettings,
    make_plan,
)
from openaudiocopy.devices.virtual import VirtualDrive, demonstration_drive
from openaudiocopy.outputs.manifest import manifest_document
from openaudiocopy.outputs.report import result_text

SESSION_WARNING = (
    "Audio selection from session 1; this CUE does not recreate data tracks or "
    "other sessions."
)


def plan_for(
    drive: VirtualDrive,
    directory: Path,
    *,
    operation: ExtractionOperation = ExtractionOperation.COPY,
    create_cue: bool = False,
) -> ExtractionPlan:
    return make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        directory,
        ExtractionSettings(use_ctdb=False, use_accuraterip=False),
        operation=operation,
        create_cue=create_cue,
    )


def native_section(result: JobResult) -> str:
    return result_text(result).split("\n---- OpenAudioCopy\n")[1]


def test_cue_warnings_belong_to_a_run_that_wrote_the_sheet(tmp_path: Path) -> None:
    drive = demonstration_drive(read_latency=0)
    plan = plan_for(drive, tmp_path, create_cue=True)
    (sheet,) = plan.output.cue_sheets
    assert SESSION_WARNING in sheet.warnings

    result = ExtractionJob(plan, drive, CancellationToken()).run()

    assert result.phase == JobPhase.COMPLETED and result.cue_sheets
    assert SESSION_WARNING in result.warnings
    assert f"Warning: {SESSION_WARNING}" in native_section(result)


def test_a_run_that_wrote_no_sheet_has_no_cue_warnings(tmp_path: Path) -> None:
    drive = demonstration_drive(read_latency=0)
    plan = plan_for(drive, tmp_path, create_cue=True)
    token = CancellationToken()

    def cancel_at_second_track(event: JobProgress) -> None:
        if event.track_number == 2:
            token.cancel()

    result = ExtractionJob(
        plan, drive, token, ExtractionProgress(plan, cancel_at_second_track)
    ).run()

    assert result.phase == JobPhase.CANCELLED and not result.cue_sheets
    assert SESSION_WARNING not in result.warnings
    assert SESSION_WARNING not in result_text(result)
    # The planned sheet, warnings included, stays in the manifest's plan.
    document = manifest_document(plan, result)
    assert SESSION_WARNING in str(document["plan"])


def test_a_test_and_copy_mismatch_is_stated_in_the_track_only(tmp_path: Path) -> None:
    drive = demonstration_drive(read_latency=0)
    plan = plan_for(drive, tmp_path, operation=ExtractionOperation.TEST_COPY)
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.phase == JobPhase.COMPLETED

    first = replace(result.tracks[0], comparison=PassComparison.MISMATCH)
    second = replace(result.tracks[1], comparison=PassComparison.UNCONFIRMED)
    warnings = (
        "Track 01 Test & Copy: Mismatch",
        f"Track 02 Test & Copy: {PassComparison.UNCONFIRMED.value}",
    )
    mismatched = replace(
        result, tracks=(first, second), warnings=result.warnings + warnings
    )

    native = native_section(mismatched)
    assert "Track  1\n     Test and copy results do not match\n" in native
    assert (
        f"Track  2\n     Test and copy: {PassComparison.UNCONFIRMED.value}\n"
    ) in native
    assert "Test & Copy:" not in native
    # The manifest keeps the warnings and each track's comparison.
    document: Any = manifest_document(plan, mismatched)
    assert all(warning in document["result"]["warnings"] for warning in warnings)


def test_a_track_that_never_finished_is_not_also_reported_as_not_compared(
    tmp_path: Path,
) -> None:
    drive = demonstration_drive(read_latency=0)
    plan = plan_for(drive, tmp_path, operation=ExtractionOperation.TEST_COPY)
    token = CancellationToken()

    def cancel_at_second_track(event: JobProgress) -> None:
        if event.track_number == 2:
            token.cancel()

    result = ExtractionJob(
        plan, drive, token, ExtractionProgress(plan, cancel_at_second_track)
    ).run()

    assert result.phase == JobPhase.CANCELLED
    assert "Track 02 Test & Copy: Not run" in result.warnings
    native = native_section(result)
    assert "Test & Copy:" not in native and "Not run" not in native
    assert "Extraction cancelled" in native
