from pathlib import Path

from pytestqt.qtbot import QtBot
from support.outputs import image_drive

from openaudiocopy.core.models.emphasis import Emphasis, EmphasisOverride
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.preferences import Preferences
from openaudiocopy.preferences.cfg import load_profile
from openaudiocopy.ui.settings import SettingsDialog
from openaudiocopy.ui.settings.outputs import OutputPresetsPage
from openaudiocopy.ui.workflows.emphasis import EmphasisDialog


def test_output_choice_is_saved_with_the_correct_preset(
    qtbot: QtBot, tmp_path: Path
) -> None:
    preferences = Preferences(tmp_path / "profile.cfg")
    preferences.update(
        {},
        outputs=(
            OutputPreset(identifier="archive"),
            OutputPreset(identifier="listening"),
        ),
    )
    dialog = SettingsDialog("compression", settings=preferences)
    qtbot.addWidget(dialog)
    page = dialog.pages["Output Presets"]
    assert isinstance(page, OutputPresetsPage)
    page.presets.setCurrentRow(1)
    page.deemphasis.setChecked(True)
    dialog.accept()
    assert preferences.path is not None
    profile = load_profile(preferences.path)
    assert not profile.outputs[0].deemphasis
    assert profile.outputs[1].deemphasis


def test_manual_override_and_closed_dialog_cannot_start_scanning(qtbot: QtBot) -> None:
    dialog = EmphasisDialog(image_drive())
    qtbot.addWidget(dialog)
    choice = dialog.choices[1]
    choice.setCurrentIndex(choice.findData(EmphasisOverride.PRESENT))
    dialog._apply()
    assert dialog.applied is not None
    assert dialog.applied.tracks[0].emphasis.status == Emphasis.PRESENT
    dialog.start()
    assert not dialog.busy
