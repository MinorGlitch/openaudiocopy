from pathlib import Path

import pytest
from PySide6.QtWidgets import QMessageBox, QPushButton
from pytestqt.qtbot import QtBot

from openaudiocopy.core.loudness.model import GainMode
from openaudiocopy.core.models.encoding import FlacSettings, Mp3Settings, OutputPreset
from openaudiocopy.preferences import Preferences
from openaudiocopy.preferences.cfg import load_profile
from openaudiocopy.ui.settings import SettingsDialog
from openaudiocopy.ui.settings.outputs import OutputPresetsPage


@pytest.fixture
def preset_dialog(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[SettingsDialog, OutputPresetsPage, list[str]]:
    preferences = Preferences(tmp_path / "current.cfg")
    preferences.update(
        {},
        outputs=(
            OutputPreset(name="Archive", replay_gain=GainMode.TRACK),
            OutputPreset(identifier="mp3", name="Portable", settings=Mp3Settings()),
        ),
    )
    dialog = SettingsDialog("compression", settings=preferences)
    qtbot.addWidget(dialog)
    page = dialog.pages["Output Presets"]
    assert isinstance(page, OutputPresetsPage)
    warnings = []

    def warn(parent: object, title: str, message: str) -> QMessageBox.StandardButton:
        # The visible selection must already match the editor while the warning
        # is open, not only after dismissing it.
        assert page.presets.currentRow() == page._index
        warnings.append(message)
        return QMessageBox.StandardButton.Ok

    monkeypatch.setattr(QMessageBox, "warning", warn)
    dialog.show()
    return dialog, page, warnings


def test_replaygain_validation_keeps_edits_with_the_selected_preset(
    preset_dialog: tuple[SettingsDialog, OutputPresetsPage, list[str]],
) -> None:
    dialog, page, warnings = preset_dialog
    original = dialog.settings.output_presets
    page.name.setText("Updated archive")
    page.codec_options.level.setValue(8)
    page.tags.setChecked(False)

    page.presets.setCurrentRow(1)

    assert len(warnings) == 1 and "tags enabled" in warnings[0]
    assert page.presets.currentRow() == page._index == 0
    assert page.name.text() == "Updated archive"
    assert page.codec_options.level.value() == 8 and not page.tags.isChecked()
    assert tuple(page._presets) == original
    assert dialog.settings.output_presets == original

    dialog.accept()
    assert len(warnings) == 2
    assert dialog.isVisible()
    assert dialog.settings.output_presets == original

    page.replay_gain.setCurrentIndex(page.replay_gain.findData(GainMode.OFF))
    page.presets.setCurrentRow(1)
    assert page.presets.currentRow() == page._index == 1
    assert page.name.text() == "Portable"
    assert page.presets.item(0).text() == "Updated archive"
    page.name.setText("Updated portable")
    page.codec_options.quality.setValue(4)
    dialog.accept()

    path = dialog.settings.path
    assert path is not None
    first, second = load_profile(path).outputs
    assert first.identifier == original[0].identifier
    assert first.name == "Updated archive" and first.settings == FlacSettings(8)
    assert not first.write_tags and first.replay_gain == GainMode.OFF
    assert second.identifier == original[1].identifier
    assert second.name == "Updated portable" and second.settings == Mp3Settings(
        vbr_quality=4
    )
    assert len(warnings) == 2


@pytest.mark.parametrize("action", ["switch", "FLAC", "MP3", "ALAC", "Opus"])
def test_invalid_name_cannot_switch_or_add_a_preset(
    preset_dialog: tuple[SettingsDialog, OutputPresetsPage, list[str]], action: str
) -> None:
    dialog, page, warnings = preset_dialog
    original = tuple(page._presets)
    page.name.clear()

    if action == "switch":
        page.presets.setCurrentRow(1)
    else:
        button = next(
            b for b in page.findChildren(QPushButton) if b.text() == "Add preset"
        )
        menu = button.menu()
        assert menu is not None
        next(item for item in menu.actions() if item.text() == action).trigger()

    assert warnings == ["Output preset needs a name"]
    assert page.presets.currentRow() == page._index == 0
    assert page.name.text() == ""
    assert page.presets.count() == 2 and tuple(page._presets) == original
    dialog.reject()
    assert dialog.settings.output_presets == original


def test_failed_selection_can_be_discarded_by_removing_the_current_preset(
    preset_dialog: tuple[SettingsDialog, OutputPresetsPage, list[str]],
) -> None:
    dialog, page, warnings = preset_dialog
    retained = dialog.settings.output_presets[1]
    page.tags.setChecked(False)
    page.presets.setCurrentRow(1)
    assert len(warnings) == 1

    page.remove.click()
    assert page.presets.currentRow() == page._index == 0
    assert page.name.text() == retained.name
    dialog.accept()

    assert dialog.settings.output_presets == (retained,)
    assert len(warnings) == 1
