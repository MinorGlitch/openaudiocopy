"""Exercise user commands through the main window and its actual dialog routes."""

from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialogButtonBox, QFileDialog, QLineEdit
from pytestqt.qtbot import QtBot
from support.audio import write_audio
from support.loudness import tone

from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.settings import SettingsDialog
from openaudiocopy.ui.workflows import CDInformationDialog
from openaudiocopy.ui.workflows.loudness import LoudnessDialog


@pytest.fixture
def window(qtbot: QtBot, tmp_path: Path) -> MainWindow:
    settings = Preferences(tmp_path / "current.cfg")
    widget = MainWindow(settings=settings)
    qtbot.addWidget(widget)
    widget.show()

    return widget


def test_empty_disc_disables_disc_commands_and_demo_can_be_ejected(
    window: MainWindow,
    qtbot: QtBot,
) -> None:
    assert not window.menus.actions["copy_wav"].isEnabled()
    assert not window.metadata.isEnabled()

    window.controller.load_demo()

    assert window.model.rowCount() == 12
    assert window.menus.actions["copy_wav"].isEnabled()

    window.drive.buttons["eject"].click()
    qtbot.waitUntil(lambda: not window.controller.media.busy)

    assert window.model.rowCount() == 0
    assert window.profiles.status.text() == "No audio CD in drive"


@pytest.mark.parametrize("category", ["eac", "drive", "compression", "database"])
def test_settings_menu_routes_to_the_requested_category(
    window: MainWindow, category: str
) -> None:
    window.menus.actions[f"settings_{category}"].trigger()
    dialog = window.active_dialog

    assert isinstance(dialog, SettingsDialog)
    assert dialog.category == category

    if category == "eac":
        assert dialog.windowTitle() == "OAC Options"
        assert window.menus.menus[0].title().replace("&", "") == "OAC"
        assert "OAC Options" in window.menus.actions["settings_eac"].text()

    if category == "database":
        action = window.menus.actions["settings_database"]
        assert dialog.windowTitle() == "Database Options"
        assert action.text() == "&Database Options..."
        assert action.shortcut().toString() == "F12"

    dialog.reject()

    assert window.active_dialog is None


def test_f9_opens_options_and_escape_dismisses(
    window: MainWindow, qtbot: QtBot
) -> None:
    window.activateWindow()
    qtbot.waitUntil(window.isActiveWindow)
    qtbot.keyClick(window, Qt.Key.Key_F9)
    qtbot.waitUntil(lambda: isinstance(window.active_dialog, SettingsDialog))
    dialog = window.active_dialog

    assert dialog is not None

    qtbot.keyClick(dialog, Qt.Key.Key_Escape)
    qtbot.waitUntil(lambda: window.active_dialog is None)


def test_select_all_and_invert_update_count_and_checkbox(window: MainWindow) -> None:
    window.controller.load_demo()
    window.menus.actions["invert_selection"].trigger()

    assert not any(t.checked for t in window.model.tracks)
    assert window.check_all.checkState() == Qt.CheckState.Unchecked
    assert window.profiles.status.text().startswith("0 / 12")

    window.menus.actions["select_all"].trigger()

    assert all(t.checked for t in window.model.tracks)

    window.model.check_rows([0], False)

    assert window.check_all.checkState() == Qt.CheckState.PartiallyChecked


def test_metadata_form_updates_session_without_a_core(
    window: MainWindow, qtbot: QtBot
) -> None:
    window.controller.load_demo()
    title = window.metadata.fields["title"]

    assert isinstance(title, QLineEdit)

    title.selectAll()
    qtbot.keyClicks(title, "New album")

    assert window.controller.disc.title == "New album"


def test_cd_information_cancel_then_commit(window: MainWindow) -> None:
    window.controller.load_demo()
    original = window.controller.disc.title
    window.menus.actions["cd_information"].trigger()
    dialog = window.active_dialog

    assert isinstance(dialog, CDInformationDialog)

    dialog.title.setText("Discard this edit")
    dialog.reject()

    assert window.controller.disc.title == original

    window.menus.actions["cd_information"].trigger()
    dialog = window.active_dialog

    assert isinstance(dialog, CDInformationDialog)

    dialog.title.setText("Accepted edit")
    dialog.buttons.button(QDialogButtonBox.StandardButton.Ok).click()

    assert window.controller.disc.title == "Accepted edit"


def test_virtual_disc_opens_the_real_extraction_workflow(
    window: MainWindow,
    tmp_path: Path,
) -> None:
    from openaudiocopy.ui.workflows.engine_extraction import EngineExtractionDialog

    window.controller.load_virtual("quick")
    window.model.check_all(False)
    window.model.check_rows([2], True)
    dialog = window.controller.start_extraction(tmp_path)
    assert isinstance(dialog, EngineExtractionDialog)
    assert [track.source.number for track in dialog.plan.tracks] == [3]
    assert dialog.context.drive is window.controller.audio_drive
    dialog.reject()


def test_cover_panel_can_be_collapsed_and_restored(window: MainWindow) -> None:
    assert window.cover.isVisible()

    window.cover_toggle.click()

    assert not window.cover.isVisible()

    window.cover_toggle.click()

    assert window.cover.isVisible()


def test_quit_action_closes_main_window(window: MainWindow, qtbot: QtBot) -> None:
    window.quit_action.trigger()
    qtbot.waitUntil(lambda: not window.isVisible())


def test_numbering_controls_update_state_and_clamp_disc_number(
    window: MainWindow,
) -> None:
    window.controller.load_demo()
    window.cover.first_track.setValue(14)
    window.cover.disc_count.setValue(3)
    window.cover.disc_number.setValue(3)

    assert window.controller.disc.first_track == 14
    assert window.controller.disc.disc_number == 3

    window.cover.disc_count.setValue(1)

    assert window.controller.disc.disc_number == 1


def test_profile_round_trip_restores_settings_and_preserves_other_profiles(
    window: MainWindow,
) -> None:
    controller = window.controller
    controller.settings.update({"drive/offset/read_samples": 6})
    controller._store_profile("Drive A")
    controller.settings.update({"drive/offset/read_samples": 102})
    controller._store_profile("Drive B")
    window.profiles.selector.setCurrentText("Drive A")
    window.menus.actions["load_profile"].trigger()

    assert controller.settings.get("drive/offset/read_samples") == 6

    window.profiles.selector.setCurrentText("Drive B")
    window.menus.actions["load_profile"].trigger()

    assert controller.settings.get("drive/offset/read_samples") == 102


def test_virtual_image_uses_the_whole_disc_even_when_no_tracks_are_checked(
    window: MainWindow,
    tmp_path: Path,
) -> None:
    from openaudiocopy.application.layout import discover_drive_layout
    from openaudiocopy.core.control import CancellationToken
    from openaudiocopy.devices.hardware.drive import HardwareDrive

    window.controller.load_virtual("quick")
    drive = window.controller.audio_drive
    assert isinstance(drive, HardwareDrive)
    layout = discover_drive_layout(drive, CancellationToken()).layout
    window.controller.audio_drive = drive.with_layout(layout)
    window.model.check_all(False)
    dialog = window.controller.start_extraction(tmp_path, image=True)
    assert len(dialog.plan.tracks) == 6
    assert dialog.plan.create_cue
    dialog.reject()


def test_cover_details_do_not_overlap_image_at_minimum_size(
    window: MainWindow, qtbot: QtBot
) -> None:
    window.controller.load_demo()
    window.resize(window.minimumSize())
    qtbot.waitUntil(lambda: window.size() == window.minimumSize())
    picture = window.cover.picture
    dimensions = window.cover.dimensions

    assert picture.geometry().bottom() < dimensions.geometry().top()
    assert window.cover.disc_number.geometry().bottom() <= window.cover.height()


def test_loudness_menu_opens_independent_window(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "tone.wav"
    write_audio(path, tone(1))
    monkeypatch.setattr(
        QFileDialog,
        "getOpenFileNames",
        lambda *_args: ([str(path)], ""),
    )
    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)
    window.show()

    window.menus.actions["replay_gain"].trigger()
    dialog = window.document_windows[-1]
    assert isinstance(dialog, LoudnessDialog)
    assert dialog.windowModality() == Qt.WindowModality.NonModal
    assert window.active_dialog is None

    dialog.scan_button.click()
    qtbot.waitUntil(lambda: not dialog.busy, timeout=5000)
    assert dialog.scan_result is not None
    window.disc_removed("removed-insertion")
    assert dialog.isVisible()
    dialog.close()
    assert not window.document_windows
    window.close()
