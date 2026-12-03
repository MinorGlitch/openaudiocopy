"""Additional presets' folder templates, edited in Compression Options."""

from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

from openaudiocopy.preferences import Preferences
from openaudiocopy.preferences.cfg import load_profile
from openaudiocopy.ui.settings.dialog import SettingsDialog
from openaudiocopy.ui.settings.outputs import OutputPresetsPage


def _page(qtbot: QtBot, tmp_path: Path) -> tuple[SettingsDialog, OutputPresetsPage]:
    dialog = SettingsDialog(
        "compression", settings=Preferences(tmp_path / "current.cfg")
    )
    qtbot.addWidget(dialog)
    page = dialog.pages["Output Presets"]
    assert isinstance(page, OutputPresetsPage)
    return dialog, page


def test_an_additional_preset_saves_its_own_folder_template(
    qtbot: QtBot, tmp_path: Path
) -> None:
    dialog, page = _page(qtbot, tmp_path)

    # The first preset writes beside the WAV files; it has no folder setting.
    assert not page.own_folder.isEnabled() and not page.folder.isEnabled()
    page._add(codec="mp3")
    assert page.own_folder.isEnabled() and not page.folder.isEnabled()
    page.own_folder.setChecked(True)
    assert page.folder.isEnabled()
    page.folder.setText("MP3/%albumartist%/%albumtitle%")
    dialog.accept()

    first, additional = load_profile(tmp_path / "current.cfg").outputs
    assert first.folder is None
    assert additional.folder == "MP3/%albumartist%/%albumtitle%"


def test_disabling_the_first_preset_makes_the_next_one_primary(
    qtbot: QtBot, tmp_path: Path
) -> None:
    _dialog, page = _page(qtbot, tmp_path)
    page._add(codec="mp3")
    page.presets.setCurrentRow(0)
    page.enabled.setChecked(False)
    page.presets.setCurrentRow(1)

    assert not page.own_folder.isEnabled()


@pytest.mark.parametrize(
    "template", ["%nosuchtoken%", "../Outside", "a/b/c/d/e/f/g/h/i"]
)
def test_an_invalid_folder_template_is_refused(
    qtbot: QtBot, tmp_path: Path, template: str
) -> None:
    _dialog, page = _page(qtbot, tmp_path)
    page._add(codec="mp3")
    page.own_folder.setChecked(True)
    page.folder.setText(template)

    with pytest.raises(ValueError, match="Output preset folder"):
        page.output_presets()
