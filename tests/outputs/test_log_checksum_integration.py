"""The frozen report preference governs native extraction and every save path."""

import re
from dataclasses import replace
from pathlib import Path

import pytest
from core.test_selected_extraction import indexed_drive
from pytestqt.qtbot import QtBot
from test_ctdb_repair_integration import setup_repair
from test_selected_extraction_ui import make_window

from openaudiocopy.application.repair_apply import apply_repair
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, JobResult
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.catalog import CatalogSettings
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.outputs.log_checksum import append_checksum
from openaudiocopy.outputs.logfile import (
    REPORT_SEPARATOR,
    read_report,
    report_bytes,
    save_report,
)
from openaudiocopy.outputs.report import result_text
from openaudiocopy.ui.workflows.engine_extraction import EngineResultsDialog


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("mode", list(OutputMode))
@pytest.mark.parametrize("operation", list(ExtractionOperation))
def test_virtual_extraction_signs_only_when_requested(
    tmp_path: Path,
    enabled: bool,
    mode: OutputMode,
    operation: ExtractionOperation,
) -> None:
    drive = indexed_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        operation=operation,
        output_mode=mode,
        catalog=CatalogSettings(0, 9999, 0, 0) if mode == OutputMode.CATALOG else None,
        selection=SampleRange(SampleFramePosition(0), SampleFramePosition(12 * 588))
        if mode == OutputMode.RANGE
        else None,
        report_checksum=enabled,
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.details is not None and result.details.report_checksum == enabled
    assert result.log_path is not None

    text = result_text(result)
    unsigned = result_text(
        replace(result, details=replace(result.details, report_checksum=False))
    )
    assert read_report(result.log_path) == text
    if enabled:
        assert text == append_checksum(unsigned)
        assert re.search(r"\n==== Log checksum [0-9A-F]{64} ====\n$", text)
    else:
        assert "Log checksum" not in text


@pytest.mark.parametrize("enabled", [False, True])
def test_ui_preference_is_frozen_before_extraction_and_save_log(
    qtbot: QtBot, tmp_path: Path, enabled: bool
) -> None:
    window = make_window(qtbot, tmp_path)
    try:
        window.controller.settings.update(
            {"tools/report_checksum": enabled, "general/display_frames": True}
        )
        plan = window.controller._plan_output(tmp_path)
        assert plan.report_checksum == enabled
        assert plan.report_frames
        window.controller.settings.update(
            {"tools/report_checksum": not enabled, "general/display_frames": False}
        )

        drive = window.controller.audio_drive
        assert drive is not None
        result = ExtractionJob(plan, drive, CancellationToken()).run()
        assert result.phase == JobPhase.COMPLETED, result.failure
        assert result.details is not None and result.details.report_checksum == enabled
        assert result.details.report_frames
        assert result.log_path is not None
        automatic = result.log_path.read_bytes()

        dialog = EngineResultsDialog(result)
        qtbot.addWidget(dialog)
        saved = tmp_path / "manual.log"
        dialog.save_log(saved)
        assert saved.read_bytes() == automatic
        assert ("Log checksum" in read_report(saved)) == enabled
    finally:
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible())


def test_save_log_preserves_signed_text_before_widget_normalization(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = append_checksum("OpenAudioCopy\nTitle: One\u2028Two\u2029Three\n")
    monkeypatch.setattr(
        "openaudiocopy.ui.workflows.engine_extraction.result_text",
        lambda _result: original,
    )
    dialog = EngineResultsDialog(JobResult("text", JobPhase.COMPLETED, True, (), None))
    qtbot.addWidget(dialog)
    path = tmp_path / "unicode.log"
    dialog.save_log(path)
    assert path.read_bytes() == report_bytes(original)


def test_append_keeps_independently_signed_reports(tmp_path: Path) -> None:
    path = tmp_path / "combined.log"
    first = append_checksum("OpenAudioCopy\nFirst report\n")
    second = append_checksum("OpenAudioCopy\nSecond report\n")
    save_report(path, first, overwrite=False)
    first_bytes = path.read_bytes()
    save_report(path, second, overwrite=False, append=True)

    assert path.read_bytes().startswith(first_bytes)
    assert read_report(path) == first + REPORT_SEPARATOR.replace("\r\n", "\n") + second


@pytest.mark.parametrize("automatic", [False, True])
@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("compatibility", [False, True])
def test_repair_preserves_original_checksum_and_signs_its_separate_outcome(
    qtbot: QtBot, tmp_path: Path, enabled: bool, automatic: bool, compatibility: bool
) -> None:
    proposal = setup_repair(
        tmp_path,
        report_checksum=enabled,
        write_report=automatic,
        eac_log_compatibility=compatibility,
    )
    original = proposal.context.original
    original_text = result_text(original)
    original_bytes = report_bytes(original_text)
    outcome = apply_repair(proposal, CancellationToken())
    if automatic:
        assert outcome.log_path is not None
        assert outcome.log_path.read_bytes().startswith(original_bytes)
        assert read_report(outcome.log_path) == outcome.log_text
    else:
        assert original.log_path is None and outcome.log_path is None
        assert not tuple(tmp_path.rglob("*.log"))
    first, repair = outcome.log_text.split(REPORT_SEPARATOR.replace("\r\n", "\n"), 1)
    assert first == original_text
    assert first.startswith("Exact Audio Copy V1.8") is compatibility
    assert "No new Test or Copy pass was performed." in repair
    if enabled:
        unsigned = repair.rsplit("\n==== Log checksum ", 1)[0]
        assert repair == append_checksum(unsigned.rstrip("\n") + "\n")
        assert repair.count("==== Log checksum ") == 1
    else:
        assert "Log checksum" not in first + repair

    dialog = EngineResultsDialog(original)
    qtbot.addWidget(dialog)
    dialog._repair_completed(outcome)
    exported = tmp_path / "repaired-export.log"
    dialog.save_log(exported)
    assert exported.read_bytes() == report_bytes(outcome.log_text)
