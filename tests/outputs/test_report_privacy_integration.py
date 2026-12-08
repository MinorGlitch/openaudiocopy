"""User-selected privacy across real jobs, report types and signed saves."""

import json
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtWidgets import QCheckBox, QDialogButtonBox
from pytestqt.qtbot import QtBot
from support.ctdb_repair import setup_repair
from support.extraction_jobs import run_extraction, saved_manifest
from support.indexed_disc import indexed_drive
from support.splitting import fixture
from support.windows import make_window

from openaudiocopy.application.repair_apply import apply_repair
from openaudiocopy.application.splitting.job import run_split
from openaudiocopy.application.splitting.model import SplitOptions
from openaudiocopy.application.splitting.prepare import prepare_split
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.cue.model import SplitMode
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.catalog import CatalogSettings
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.outputs.log_checksum import append_checksum
from openaudiocopy.outputs.logfile import read_report
from openaudiocopy.outputs.report import result_text
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.settings import SettingsDialog
from openaudiocopy.ui.workflows.engine_extraction import EngineResultsDialog


def report_strings(path: Path) -> str:
    def strings(value: object) -> Iterator[str]:
        if isinstance(value, str):
            yield value
        elif isinstance(value, dict):
            for item in value.values():
                yield from strings(item)
        elif isinstance(value, list):
            for item in value:
                yield from strings(item)

    return "\n".join(strings(json.loads(path.read_text())))


@pytest.mark.parametrize("private", [False, True])
@pytest.mark.parametrize("mode", list(OutputMode))
def test_virtual_extraction_keeps_runtime_paths_but_projects_saved_reports(
    tmp_path: Path, private: bool, mode: OutputMode
) -> None:
    drive = indexed_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        output_mode=mode,
        operation=ExtractionOperation.TEST_COPY,
        catalog=CatalogSettings(0, 9999, 0, 0) if mode == OutputMode.CATALOG else None,
        selection=SampleRange(SampleFramePosition(0), SampleFramePosition(12 * 588))
        if mode == OutputMode.RANGE
        else None,
        encodings=(OutputPreset(),),
        create_cue=mode in (OutputMode.TRACKS, OutputMode.IMAGE),
        private_report_paths=private,
    )
    result = run_extraction(plan, drive, CancellationToken())
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.directory is not None and result.log_path is not None
    assert result.details is not None
    assert result.details.private_report_paths is private
    assert Path(result.details.encoder_configurations[0].executable).is_absolute()
    assert all(
        output.path.is_absolute() and output.path.is_file() for output in result.outputs
    )
    text = read_report(result.log_path)
    assert text == result_text(result)
    if mode != OutputMode.INDICES:
        for output in result.outputs:
            expected = (
                output.path.relative_to(result.directory).as_posix()
                if private
                else str(output.path)
            )
            assert f"Filename {expected}" in text
    unsigned = result_text(
        replace(result, details=replace(result.details, report_checksum=False))
    )
    assert text == append_checksum(unsigned)
    if private:
        assert str(tmp_path) not in text
        for path in result.directory.rglob("*.json"):
            assert str(tmp_path) not in report_strings(path), path
    else:
        manifest = result.directory / plan.manifest_filename
        assert str(tmp_path) in report_strings(manifest)
    for sheet in result.cue_sheets:
        assert str(tmp_path) not in sheet.read_text()
    manifest = saved_manifest(result)
    assert manifest["plan"]["private_report_paths"] is private
    expected_path = (
        result.outputs[0].path.relative_to(result.directory).as_posix()
        if private
        else str(result.outputs[0].path)
    )
    assert manifest["result"]["outputs"][0]["path"] == expected_path


def mentions(text: str, path: Path) -> bool:
    """Whether the text names the path, as written or as an error quotes it.

    An OSError quotes its file name with repr, which doubles each Windows
    backslash.
    """
    return str(path) in text or str(path).replace("\\", "\\\\") in text


@pytest.mark.parametrize("private", [False, True])
def test_failed_write_keeps_the_error_but_hides_its_path_in_saved_reports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, private: bool
) -> None:
    secret = tmp_path / "Personal Folder" / "Someone's file.wav"

    def fail(**_kwargs: object) -> None:
        raise PermissionError(13, "Permission denied", str(secret))

    monkeypatch.setattr("openaudiocopy.core.jobs.runner.publish_wave", fail)
    drive = indexed_drive()
    plan = make_plan(
        drive.info, drive.layout, [1], {}, tmp_path, private_report_paths=private
    )
    result = run_extraction(plan, drive, CancellationToken())

    # The file write error belongs to its track; the extraction completes.
    assert result.phase == JobPhase.COMPLETED and result.failure is None
    message = str(PermissionError(13, "Permission denied", str(secret)))
    assert [error.message for error in result.output_errors] == [message]
    text = result_text(result)
    assert "There were errors" in text and "     File write error\n" in text
    assert mentions(text, secret) is not private
    assert mentions(text, tmp_path) is not private
    assert result.directory is not None
    manifest = report_strings(result.directory / plan.manifest_filename)
    assert (str(tmp_path) in manifest) is not private


@pytest.mark.parametrize("private", [False, True])
def test_settings_persist_and_save_log_uses_the_frozen_choice(
    qtbot: QtBot, tmp_path: Path, private: bool
) -> None:
    window = make_window(qtbot, tmp_path)
    try:
        settings = window.controller.settings
        assert settings.get("tools/private_report_paths") is True
        dialog = SettingsDialog("eac", settings=settings)
        qtbot.addWidget(dialog)
        controls = dialog.pages["Tools"].controls
        option = controls["private_report_paths"]
        report = controls["write_report"]
        assert isinstance(option, QCheckBox) and isinstance(report, QCheckBox)
        assert not option.property("unimplemented")
        report.setChecked(False)
        checksum = controls["report_checksum"]
        assert checksum.isEnabled()
        assert not report.property("unimplemented")
        assert not checksum.property("unimplemented")
        assert option.isEnabled()  # Save Log must still honor the user's choice.
        option.setChecked(private)
        dialog.buttons.button(QDialogButtonBox.StandardButton.Ok).click()
        assert Preferences(settings.path).get("tools/private_report_paths") is private

        plan = window.controller._plan_output(tmp_path)
        assert plan.private_report_paths is private
        assert not plan.write_report
        settings.update({"tools/private_report_paths": not private})
        drive = window.controller.audio_drive
        assert drive is not None
        result = run_extraction(plan, drive, CancellationToken())
        assert result.phase == JobPhase.COMPLETED, result.failure
        assert (
            result.details is not None
            and result.details.private_report_paths is private
        )
        assert result.log_path is None
        results = EngineResultsDialog(result)
        qtbot.addWidget(results)
        destination = tmp_path / "Different folder"
        destination.mkdir()
        saved = destination / "export.log"
        results.save_log(saved)
        assert read_report(saved) == result_text(result)
        assert (str(tmp_path) in read_report(saved)) is not private
    finally:
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible())


@pytest.mark.parametrize("private", [False, True])
def test_split_reports_and_encoder_receipts_share_the_policy(
    tmp_path: Path, private: bool
) -> None:
    cue = fixture(tmp_path, "single", flac=True)
    cue.write_text(
        cue.read_text().replace('"image.flac"', f'"{tmp_path / "image.flac"}"')
    )
    options = SplitOptions(
        SplitMode.CORRECTED, encodings=(OutputPreset(),), private_report_paths=private
    )
    token = CancellationToken()
    plan = prepare_split(cue, tmp_path, options, token)
    result = run_split(plan, token)
    assert result.status == "Completed", result.error
    assert all(
        output.path.is_absolute() and output.path.is_file() for output in result.outputs
    )
    receipt = result.directory / "split.log"
    assert (str(tmp_path) in receipt.read_text()) is not private
    for report in result.directory.rglob("*.json"):
        assert (str(tmp_path) in report_strings(report)) is not private, report
    manifest = json.loads((result.directory / "split.json").read_text())
    assert manifest["private_report_paths"] is private
    for sheet in result.cue_sheets:
        assert str(tmp_path) not in sheet.read_text()


@pytest.mark.parametrize("private", [False, True])
def test_repair_uses_original_privacy_choice_and_preserves_signed_read_log(
    tmp_path: Path, private: bool
) -> None:
    proposal = setup_repair(tmp_path, private_report_paths=private)
    original = proposal.context.original
    assert original.log_path is not None
    before = original.log_path.read_bytes()
    outcome = apply_repair(proposal, CancellationToken())
    assert outcome.log_path is not None
    assert outcome.log_path.read_bytes().startswith(before)
    assert (str(tmp_path) in read_report(outcome.log_path)) is not private
    report = proposal.context.plan.output_directory / "repair.json"
    assert (str(tmp_path) in report_strings(report)) is not private
