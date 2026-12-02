"""Opt-in EAC headers change the title and heading and drop native sections."""

from dataclasses import replace
from importlib.metadata import version
from pathlib import Path

import pytest
from PySide6.QtWidgets import QCheckBox
from pytestqt.qtbot import QtBot
from support.extraction_jobs import run_extraction, saved_manifest
from support.indexed_disc import indexed_drive, interval
from support.windows import make_window

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.catalog import CatalogSettings
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.core.verification.ctdb.model import CTDBPassResult
from openaudiocopy.outputs.log_checksum import append_checksum
from openaudiocopy.outputs.logfile import read_report
from openaudiocopy.outputs.report import result_text
from openaudiocopy.outputs.report_ctdb import ctdb_lines
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.settings import SettingsDialog
from openaudiocopy.ui.workflows.engine_extraction import EngineResultsDialog

NATIVE_SECTION = "\n---- OpenAudioCopy\n"
NATIVE_CTDB_HEADING = "---- CUETools DB verification"
PLUGIN_HEADING = "---- CUETools DB Plugin V2.2.6"

# Every operation with track files, then each other arrangement once, alternating
# between a test-only operation, which writes no audio, and operations that do.
OPERATIONS_AND_ARRANGEMENTS = (
    *((operation, OutputMode.TRACKS) for operation in ExtractionOperation),
    (ExtractionOperation.COPY, OutputMode.IMAGE),
    (ExtractionOperation.TEST, OutputMode.RANGE),
    (ExtractionOperation.TEST_COPY, OutputMode.INDICES),
    (ExtractionOperation.TEST, OutputMode.CATALOG),
)


@pytest.mark.parametrize(("operation", "mode"), OPERATIONS_AND_ARRANGEMENTS)
def test_compatibility_changes_only_headers_and_native_sections_before_signing(
    tmp_path: Path, mode: OutputMode, operation: ExtractionOperation
) -> None:
    drive = indexed_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        output_mode=mode,
        operation=operation,
        selection=interval(0, 12) if mode == OutputMode.RANGE else None,
        catalog=CatalogSettings(0, 1, 0, 0) if mode == OutputMode.CATALOG else None,
        eac_log_compatibility=True,
    )
    result = run_extraction(plan, drive, CancellationToken())

    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.details is not None and result.details.eac_log_compatibility
    unsigned = replace(result, details=replace(result.details, report_checksum=False))
    assert unsigned.details is not None
    native = replace(
        unsigned,
        details=replace(unsigned.details, eac_log_compatibility=False),
    )
    compatible_text = result_text(unsigned)
    native_text = result_text(native)
    compatible_lines = compatible_text.splitlines()
    native_body, _, native_section = native_text.partition(NATIVE_SECTION)
    native_lines = native_body.splitlines()

    assert compatible_lines[0] == "Exact Audio Copy V1.8 from 15. July 2024"
    assert compatible_lines[2].startswith("EAC extraction logfile from ")
    assert native_lines[0] == f"OpenAudioCopy {version('openaudiocopy')}"
    assert native_lines[2].startswith("OpenAudioCopy extraction logfile from ")
    assert compatible_lines[2].removeprefix("EAC ") == native_lines[2].removeprefix(
        "OpenAudioCopy "
    )
    assert compatible_lines[1] == native_lines[1] == ""
    # The EAC-format body is the same in both modes; only the CTDB section's
    # name differs, and only normal logs add the OpenAudioCopy section.
    compatible_body = [
        NATIVE_CTDB_HEADING if line == PLUGIN_HEADING else line
        for line in compatible_lines[3:]
    ]
    assert compatible_body == native_lines[3:]
    assert "---- OpenAudioCopy" not in compatible_text
    assert native_section
    assert all(
        warning in native_section
        for warning in result.warnings
        if not any(marker in warning for marker in ("/", "\\"))
    )

    assert result.log_path is not None
    assert read_report(result.log_path) == append_checksum(compatible_text)
    assert result_text(result) != append_checksum(native_text)
    assert result.directory is not None
    manifest = saved_manifest(result)
    assert manifest["writer"] == {
        "name": "OpenAudioCopy",
        "version": version("openaudiocopy"),
    }
    assert manifest["plan"]["eac_log_compatibility"] is True
    assert manifest["result"]["details"]["writer_version"] == version("openaudiocopy")
    # Facts left out of a compatible log remain in the manifest.
    assert manifest["result"].get("warnings", []) == list(result.warnings)


@pytest.mark.parametrize(
    ("compatible", "heading"),
    [(False, NATIVE_CTDB_HEADING), (True, PLUGIN_HEADING)],
)
def test_ctdb_section_takes_the_plugin_name_only_in_compatibility_mode(
    compatible: bool, heading: str
) -> None:
    found = CTDBPassResult(
        VerificationStatus.ABSENT,
        "Not in the database",
        disc_id="AbCdEf",
        database_entries=0,
        kind=ReadPass.COPY,
    )

    assert ctdb_lines((found,), compatible=compatible) == [
        "",
        heading,
        "",
        "[CTDB TOCID: AbCdEf] disk not present in database",
    ]


@pytest.mark.parametrize("enabled", [False, True])
def test_checkbox_persists_and_manual_saving_keeps_frozen_header(
    qtbot: QtBot, tmp_path: Path, enabled: bool
) -> None:
    window = make_window(qtbot, tmp_path)
    try:
        settings = window.controller.settings
        assert settings.get("tools/eac_log_compatibility") is False
        dialog = SettingsDialog("eac", settings=settings)
        qtbot.addWidget(dialog)
        option = dialog.pages["Tools"].controls["eac_log_compatibility"]
        assert isinstance(option, QCheckBox)
        assert not option.isChecked() and not option.property("unimplemented")
        option.setChecked(enabled)
        dialog.accept()
        assert Preferences(settings.path).get("tools/eac_log_compatibility") is enabled

        plan = window.controller._plan_output(tmp_path)
        assert plan.eac_log_compatibility is enabled
        settings.update({"tools/eac_log_compatibility": not enabled})
        drive = window.controller.audio_drive
        assert drive is not None
        result = run_extraction(plan, drive, CancellationToken())
        assert result.phase == JobPhase.COMPLETED, result.failure
        assert result.details is not None
        assert result.details.eac_log_compatibility is enabled
        assert result.log_path is not None

        results = EngineResultsDialog(result)
        qtbot.addWidget(results)
        saved = tmp_path / "manual.log"
        results.save_log(saved)
        assert saved.read_bytes() == result.log_path.read_bytes()
        assert read_report(saved).startswith("Exact Audio Copy V1.8") is enabled
    finally:
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible())
