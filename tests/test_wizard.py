"""Setup navigation cannot mutate preferences until Finish."""

from pathlib import Path

import pytest
from PySide6.QtWidgets import QCheckBox, QLineEdit, QRadioButton, QWizard
from pytestqt.qtbot import QtBot

from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.settings import ConfigurationWizard, SettingsDialog
from openaudiocopy.ui.settings.wizard import SetupPage


@pytest.fixture
def preferences(tmp_path: Path) -> Preferences:
    settings = Preferences(tmp_path / "current.cfg")
    settings.update({"naming/scheme": "original"})
    settings.update({"drive/extraction/mode": "secure"})

    return settings


def test_cancel_after_back_and_next_leaves_preferences_unchanged(
    qtbot: QtBot, preferences: Preferences
) -> None:
    wizard = ConfigurationWizard(settings=preferences)
    qtbot.addWidget(wizard)
    wizard.show()
    wizard.next()
    wizard.next()

    assert wizard.currentId() == SetupPage.EXTRACTION

    wizard.extraction.fast.click()
    wizard.next()
    wizard.encoder.flac.click()
    wizard.back()

    assert wizard.extraction.fast.isChecked()

    wizard.next()

    assert wizard.encoder.flac.isChecked()

    wizard.reject()

    assert preferences.get("drive/extraction/mode") == "secure"
    assert "encoding/primary/enabled" not in preferences.snapshot.values
    assert preferences.get("naming/scheme") == "original"


def test_finish_applies_only_selected_configuration(
    qtbot: QtBot, preferences: Preferences
) -> None:
    wizard = ConfigurationWizard(settings=preferences)
    qtbot.addWidget(wizard)
    wizard.show()

    wizard.next()
    wizard.next()
    wizard.extraction.fast.click()

    wizard.next()
    wizard.encoder.flac.click()

    wizard.next()
    wizard.metadata.email.setText("preview@example.invalid")

    wizard.next()
    wizard.filename.naming.setCurrentIndex(1)
    wizard.next()

    assert wizard.currentId() == SetupPage.FINISH
    assert "metadata/musicbrainz/contact" not in preferences.snapshot.values
    assert "Burst mode" in wizard.finish_page.summary.text()

    wizard.button(QWizard.WizardButton.FinishButton).click()

    assert preferences.get("drive/extraction/mode") == "burst"
    assert preferences.output_presets[0].codec == "flac"
    assert preferences.output_presets[0].executable == ""
    assert preferences.get("naming/scheme") == "%tracknr2% - %title%"
    assert preferences.get("metadata/musicbrainz/contact") == "preview@example.invalid"
    assert "encoding/primary/program" not in preferences.snapshot.values


def test_deselecting_demo_drive_skips_preferences_and_preserves_existing_mode(
    qtbot: QtBot, preferences: Preferences
) -> None:
    preferences.update({"drive/extraction/mode": "paranoid"})
    wizard = ConfigurationWizard(settings=preferences)
    qtbot.addWidget(wizard)
    wizard.show()
    wizard.next()
    wizard.drives.drive.setChecked(False)
    wizard.next()

    assert wizard.currentId() == SetupPage.ENCODER

    for _ in range(3):
        wizard.next()

    assert wizard.currentId() == SetupPage.FINISH

    wizard.button(QWizard.WizardButton.FinishButton).click()

    assert preferences.get("drive/extraction/mode") == "paranoid"
    assert preferences.get("naming/scheme") == "original"
    assert "encoding/primary/scheme" not in preferences.snapshot.values


def test_editor_settings_dependencies_and_cancel(
    qtbot: QtBot, preferences: Preferences
) -> None:
    dialog = SettingsDialog("editor", settings=preferences)
    qtbot.addWidget(dialog)
    controls = dialog.pages["Editor"].controls
    disk = controls["disk"]
    temporary_path = controls["temporary_path"]
    undo = controls["undo_enabled"]

    assert isinstance(disk, QRadioButton)
    assert isinstance(temporary_path, QLineEdit)
    assert isinstance(undo, QCheckBox)
    assert not temporary_path.isEnabled()

    disk.click()

    assert temporary_path.isEnabled()

    temporary_path.setText("/not-a-real-demo-path")
    undo.click()

    assert not controls["undo_path"].isEnabled()

    dialog.reject()

    assert "editor/general/temporary_path" not in preferences.snapshot.values
