"""Real Qt settings, native-profile import and compressed extraction commands."""

from pathlib import Path

import pytest
from outputs.helpers import image_drive
from PySide6.QtWidgets import QFileDialog
from pytestqt.qtbot import QtBot

from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.encoding import FlacSettings, OutputPreset
from openaudiocopy.preferences import Preferences, Profile, ProfileStore
from openaudiocopy.preferences.cfg import load_profile, save_profile
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.settings import SettingsDialog
from openaudiocopy.ui.settings.outputs import OutputPresetsPage
from openaudiocopy.ui.workflows.engine_extraction import EngineExtractionDialog
from openaudiocopy.ui.workflows.profile_import import ProfileImportDialog


def test_output_presets_stage_edits_and_selected_executable(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    preferences = Preferences(tmp_path / "current.cfg")
    original = preferences.output_presets
    cancelled = SettingsDialog("compression", settings=preferences)
    qtbot.addWidget(cancelled)
    page = cancelled.pages["Output Presets"]
    assert isinstance(page, OutputPresetsPage)
    page.codec_options.level.setValue(8)
    cancelled.reject()
    assert preferences.output_presets == original

    accepted = SettingsDialog("compression", settings=preferences)
    qtbot.addWidget(accepted)
    page = accepted.pages["Output Presets"]
    assert isinstance(page, OutputPresetsPage)
    page.name.setText("My archive")
    page.codec_options.level.setValue(8)
    page.enabled.setChecked(False)
    monkeypatch.setattr(
        QFileDialog, "getOpenFileName", lambda *_args: ("/my encoder", "")
    )
    page._browse()
    page._add()
    page.name.setText("Quick copy")
    page.codec_options.level.setValue(0)
    accepted.accept()
    saved = load_profile(tmp_path / "current.cfg").outputs
    assert saved[0].name == "My archive" and not saved[0].enabled
    assert saved[0].settings == FlacSettings(8) and saved[0].executable == "/my encoder"
    assert saved[1].name == "Quick copy" and saved[1].settings == FlacSettings(0)


@pytest.mark.parametrize("include_outputs", [True, False])
def test_native_profile_import_dialog_preserves_or_explicitly_skips_presets(
    qtbot: QtBot,
    tmp_path: Path,
    include_outputs: bool,
) -> None:
    preferences = Preferences()
    original = preferences.output_presets
    store = ProfileStore(tmp_path / "profiles", preferences)
    incoming = OutputPreset(
        identifier="custom",
        name="Disabled archive",
        settings=FlacSettings(8),
        enabled=False,
    )
    path = tmp_path / "source.cfg"
    save_profile(path, Profile("Source", outputs=(incoming,)))
    dialog = ProfileImportDialog(path, store)
    qtbot.addWidget(dialog)
    qtbot.waitUntil(lambda: dialog.save_button.isEnabled())
    assert dialog.import_outputs.isChecked()
    dialog.import_outputs.setChecked(include_outputs)
    dialog.save_button.click()
    qtbot.waitUntil(lambda: dialog.saved_name is not None)
    saved = load_profile(tmp_path / "profiles/source.cfg")
    assert saved.outputs == ((incoming,) if include_outputs else original)


@pytest.mark.parametrize("command", ["copy_compressed", "image_compressed"])
def test_compressed_commands_run_real_pipeline(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
) -> None:
    window = MainWindow(
        settings=Preferences(tmp_path / "current.cfg"),
        library_path=tmp_path / "library.sqlite3",
    )
    qtbot.addWidget(window)
    window.controller.load_drive(image_drive())
    monkeypatch.setattr(window.controller, "_choose_output_directory", lambda: tmp_path)
    window.controller.execute(command)
    dialog = window.active_dialog
    assert isinstance(dialog, EngineExtractionDialog)
    assert dialog.plan.encodings == (OutputPreset(),)
    dialog.start()
    qtbot.waitUntil(lambda: dialog.job_result is not None, timeout=10000)
    result = dialog.job_result
    assert result is not None and result.phase == JobPhase.COMPLETED, result
    assert result.outputs and all(
        item.path.suffix == ".flac" for item in result.outputs
    )
    assert not result.retained_audio
    assert result.encodings and all(item.validation for item in result.encodings)
    tasks = window.controller.workspaces.current.extractions
    assert tasks is not None and not tasks.store.has_pending()
    assert tasks.store.load(result.job_id).result == result
    qtbot.waitUntil(lambda: not window.controller.engine.busy)
