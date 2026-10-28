"""Settings edits must be reversible and controls must reflect their dependencies."""

from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialogButtonBox,
    QLineEdit,
    QRadioButton,
    QSpinBox,
)
from pytestqt.qtbot import QtBot

from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.settings import SettingsDialog


@pytest.fixture
def preferences(tmp_path: Path) -> Preferences:
    return Preferences(tmp_path / "current.cfg")


@pytest.mark.parametrize(
    ("category", "title", "parent_key", "child_key"),
    [
        ("eac", "General", "handle_unknown_cd", "query_unknown_cd"),
        ("eac", "Tools", "write_report", "report_checksum"),
        ("eac", "Normalize", "enabled", "target"),
        ("drive", "Extraction Method", "secure", "accurate_stream"),
        ("compression", "ID3 Tag", "v1", "v11"),
        ("metadata", "Local freedb", "enabled", "path"),
        ("editor", "Editor", "undo_enabled", "undo_path"),
    ],
)
def test_dependent_options_stay_below_and_indented_from_their_parent(
    qtbot: QtBot,
    preferences: Preferences,
    category: str,
    title: str,
    parent_key: str,
    child_key: str,
) -> None:
    dialog = SettingsDialog(category, settings=preferences)
    qtbot.addWidget(dialog)
    dialog.tabs.setCurrentIndex(list(dialog.pages).index(title))
    dialog.show()
    page = dialog.pages[title]
    parent, child = page.controls[parent_key], page.controls[child_key]
    qtbot.waitUntil(lambda: child.isVisible())
    parent_position, child_position = (
        parent.mapTo(page, QPoint()),
        child.mapTo(page, QPoint()),
    )

    assert child_position.x() >= parent_position.x() + 16
    assert child_position.y() >= parent_position.y() + parent.height()


def test_cancel_discards_edits_and_ok_survives_reopening(
    qtbot: QtBot, preferences: Preferences
) -> None:
    original = "drive/offset/read_samples"
    preferences.update({original: 6})
    dialog = SettingsDialog("drive", settings=preferences)
    qtbot.addWidget(dialog)
    offset = dialog.pages["Offset / Speed"].controls["read_samples"]

    assert isinstance(offset, QSpinBox)

    offset.setValue(102)
    dialog.reject()

    assert preferences.get(original) == 6

    accepted = SettingsDialog("drive", settings=preferences)
    qtbot.addWidget(accepted)
    updated = accepted.pages["Offset / Speed"].controls["read_samples"]

    assert isinstance(updated, QSpinBox)

    updated.setValue(-30)
    accepted.buttons.button(QDialogButtonBox.StandardButton.Ok).click()
    reopened = SettingsDialog("drive", settings=preferences)
    qtbot.addWidget(reopened)

    assert reopened.values()[original] == -30


def test_extraction_mode_controls_drive_features(
    qtbot: QtBot, preferences: Preferences
) -> None:
    dialog = SettingsDialog("drive", settings=preferences)
    qtbot.addWidget(dialog)
    controls = dialog.pages["Extraction Method"].controls
    feature = controls["accurate_stream"]
    secure = controls["secure"]
    burst = controls["burst"]

    assert isinstance(secure, QRadioButton)
    assert isinstance(burst, QRadioButton)
    assert burst.isChecked()
    assert not feature.isEnabled()

    secure.click()

    assert feature.isEnabled()

    burst.click()

    assert not feature.isEnabled()
    assert not secure.isChecked()

    secure.click()

    assert feature.isEnabled()


def test_connected_secure_controls_are_not_marked_as_unimplemented(
    qtbot: QtBot, preferences: Preferences
) -> None:
    dialog = SettingsDialog("drive", settings=preferences)
    qtbot.addWidget(dialog)
    controls = dialog.pages["Extraction Method"].controls

    for name in ("secure", "burst", "accurate_stream", "audio_cache", "c2_errors"):
        assert not controls[name].property("unimplemented")

    for name in ("fast", "paranoid", "disable_cache"):
        assert controls[name].property("unimplemented")


def test_escape_discards_typed_changes(qtbot: QtBot, preferences: Preferences) -> None:
    dialog = SettingsDialog("metadata", settings=preferences)
    qtbot.addWidget(dialog)
    email = dialog.pages["AccurateRip meta"].controls["email"]

    assert isinstance(email, QLineEdit)

    email.setText("demo@example.invalid")
    dialog.show()
    qtbot.keyClick(dialog, Qt.Key.Key_Escape)

    assert "metadata/online/email" not in preferences.snapshot.values
    assert not dialog.isVisible()


def test_playlist_suboptions_and_directory_depend_on_parent_choice(
    qtbot: QtBot, preferences: Preferences
) -> None:
    dialog = SettingsDialog("eac", settings=preferences)
    qtbot.addWidget(dialog)
    controls = dialog.pages["Tools"].controls
    playlist = controls["playlist"]

    assert isinstance(playlist, QCheckBox)
    assert not controls["playlist_extended"].isEnabled()

    playlist.click()

    assert controls["playlist_extended"].isEnabled()

    directories = dialog.pages["Directories"].controls
    specified = directories["use_directory"]

    assert isinstance(specified, QRadioButton)
    assert not directories["path"].isEnabled()

    specified.click()

    assert directories["path"].isEnabled()


def test_all_settings_tabs_are_visible_and_keyboard_cycles_pages(
    qtbot: QtBot, preferences: Preferences
) -> None:
    dialog = SettingsDialog("eac", settings=preferences)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.activateWindow()
    dialog.tabs.setFocus()
    qtbot.waitUntil(dialog.isActiveWindow)
    qtbot.keyClick(dialog, Qt.Key.Key_Tab, Qt.KeyboardModifier.ControlModifier)

    assert dialog.tabs.currentIndex() == 1

    dialog.tabs.setCurrentIndex(10)

    assert dialog.tabs.tabText(10) == "Audio Plugins"

    widget = dialog.tabs.widget(10)

    assert widget is not None
    assert widget.isVisible()


def test_filename_preview_tracks_template_and_space_option(
    qtbot: QtBot, preferences: Preferences
) -> None:
    dialog = SettingsDialog("eac", settings=preferences)
    qtbot.addWidget(dialog)
    page = dialog.pages["Filename"]
    scheme = page.controls["scheme"]
    underscores = page.controls["replace_spaces"]

    assert isinstance(scheme, QLineEdit)
    assert isinstance(underscores, QCheckBox)

    example = page.findChild(QLineEdit, "filename_example")

    assert example is not None

    scheme.setText("%artist% - %tracknr2% - %title%")

    assert example.text() == "ABBA - 03 - Dancing Queen"

    underscores.click()

    assert example.text() == "ABBA_-_03_-_Dancing_Queen"


def test_proxy_password_is_not_persisted(
    qtbot: QtBot, preferences: Preferences
) -> None:
    dialog = SettingsDialog("metadata", settings=preferences)
    qtbot.addWidget(dialog)
    password = dialog.findChild(QLineEdit, "proxy_password")

    assert password is not None

    password.setText("test-only-secret-value")
    dialog.accept()
    saved_text = preferences.path.read_text() if preferences.path is not None else ""

    assert "test-only-secret-value" not in saved_text
    assert not any("password" in key for key in preferences.snapshot.values)


def test_factory_preferences_precede_wizard_and_profile_overrides(
    qtbot: QtBot, preferences: Preferences
) -> None:
    drive = SettingsDialog("drive", settings=preferences)
    eac = SettingsDialog("eac", settings=preferences)
    qtbot.addWidget(drive)
    qtbot.addWidget(eac)
    values = drive.values()

    assert values["drive/extraction/mode"] == "burst"
    assert values["drive/extraction/accurate_stream"] is True
    assert values["drive/extraction/audio_cache"] is True
    assert values["drive/extraction/c2_errors"] is False
    assert values["drive/extraction/disable_cache"] is False
    assert eac.values()["extraction/recovery_quality"] == "medium"

    normalize = eac.pages["Normalize"].controls

    assert eac.values()["normalization/enabled"] is False

    for key, expected in (
        ("target", 98),
        ("lower_threshold", 85),
        ("upper_threshold", 99),
    ):
        control = normalize[key]

        assert isinstance(control, QSpinBox)
        assert (control.minimum(), control.maximum(), control.value()) == (
            0,
            100,
            expected,
        )

    preferences.update({"drive/extraction/mode": "secure"})
    preferences.update({"drive/extraction/audio_cache": False})
    profile = SettingsDialog("drive", settings=preferences)
    qtbot.addWidget(profile)

    assert profile.values()["drive/extraction/mode"] == "secure"
    assert profile.values()["drive/extraction/audio_cache"] is False
