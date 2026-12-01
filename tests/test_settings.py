"""Settings edits must be reversible and controls must reflect their dependencies."""

from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialogButtonBox,
    QLineEdit,
    QPushButton,
    QRadioButton,
    QSpinBox,
)
from pytestqt.qtbot import QtBot

from openaudiocopy.core.models.recovery import SecureSettings
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.settings import SettingsDialog


@pytest.fixture
def preferences(tmp_path: Path) -> Preferences:
    return Preferences(tmp_path / "current.cfg")


def test_extended_recovery_is_saved_and_reopened(
    qtbot: QtBot, preferences: Preferences
) -> None:
    dialog = SettingsDialog("eac", settings=preferences)
    qtbot.addWidget(dialog)
    quality = dialog.findChild(QComboBox, "recovery_quality")
    assert quality is not None
    assert [quality.itemText(i) for i in range(quality.count())] == [
        "Low",
        "Medium",
        "High",
        "Extended",
    ]
    quality.setCurrentText("Extended")
    dialog.accept()

    reopened = Preferences(preferences.path)
    assert reopened.get("extraction/recovery_quality") == "extended"
    updated = SettingsDialog("eac", settings=reopened)
    qtbot.addWidget(updated)
    control = updated.findChild(QComboBox, "recovery_quality")
    assert control is not None and control.currentText() == "Extended"


@pytest.mark.parametrize(
    ("category", "title", "parent_key", "child_key"),
    [
        ("eac", "General", "handle_unknown_cd", "query_unknown_cd"),
        ("eac", "Tools", "write_report", "report_checksum"),
        ("eac", "Normalize", "enabled", "target"),
        ("drive", "Extraction Method", "secure", "accurate_stream"),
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
        assert name not in controls


def test_escape_discards_typed_changes(qtbot: QtBot, preferences: Preferences) -> None:
    dialog = SettingsDialog("metadata", settings=preferences)
    qtbot.addWidget(dialog)
    email = dialog.pages["Metadata Provider"].findChild(QLineEdit, "contact")

    assert isinstance(email, QLineEdit)

    email.setText("demo@example.invalid")
    dialog.show()
    qtbot.keyClick(dialog, Qt.Key.Key_Escape)

    assert "metadata/musicbrainz/contact" not in preferences.snapshot.values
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

    last = len(dialog.pages) - 1
    dialog.tabs.setCurrentIndex(last)

    assert dialog.tabs.tabText(last) == "Audio Plugins"

    widget = dialog.tabs.widget(last)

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


def test_unused_proxy_settings_are_not_offered(
    qtbot: QtBot, preferences: Preferences
) -> None:
    dialog = SettingsDialog("metadata", settings=preferences)
    qtbot.addWidget(dialog)
    password = dialog.findChild(QLineEdit, "proxy_password")

    assert password is None
    assert tuple(dialog.pages) == ("Metadata Provider",)
    dialog.accept()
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
    assert "drive/extraction/disable_cache" not in values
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


def speed_choices(dialog: SettingsDialog) -> list[tuple[str, int]]:
    speed = dialog.findChild(QComboBox, "speed_kbps")
    assert speed is not None
    return [(speed.itemText(i), speed.itemData(i)) for i in range(speed.count())]


def test_speed_selection_offers_nominal_requests_until_the_drive_is_detected(
    qtbot: QtBot, preferences: Preferences
) -> None:
    dialog = SettingsDialog("drive", settings=preferences)
    qtbot.addWidget(dialog)

    assert speed_choices(dialog) == [
        ("Automatic", 0),
        ("1×", 176),
        ("2×", 352),
        ("4×", 704),
        ("8×", 1408),
        ("16×", 2816),
        ("24×", 4224),
        ("32×", 5632),
        ("48×", 8448),
    ]
    speed = dialog.findChild(QComboBox, "speed_kbps")
    assert speed is not None and speed.currentData() == 0
    speed.setCurrentIndex(speed.findData(704))
    dialog.accept()

    assert preferences.get("drive/offset/speed_kbps") == 704


def test_speed_selection_lists_the_speeds_the_drive_reported(
    qtbot: QtBot, preferences: Preferences
) -> None:
    preferences.update({"drive/offset/speed_kbps": 704})

    dialog = SettingsDialog(
        "drive", settings=preferences, selectable_speeds=(1765, 2823, 4234)
    )
    qtbot.addWidget(dialog)

    # The saved 4x request stays selected and is marked: this drive answers
    # it with its lowest speed.
    assert speed_choices(dialog) == [
        ("Automatic", 0),
        ("4× (704 kB/s), not offered by this drive", 704),
        ("10× (1765 kB/s)", 1765),
        ("16× (2823 kB/s)", 2823),
        ("24× (4234 kB/s)", 4234),
    ]
    speed = dialog.findChild(QComboBox, "speed_kbps")
    assert speed is not None and speed.currentData() == 704
    speed.setCurrentIndex(speed.findData(1765))
    dialog.accept()

    assert preferences.get("drive/offset/speed_kbps") == 1765
    reopened = SettingsDialog(
        "drive", settings=preferences, selectable_speeds=(1765, 2823, 4234)
    )
    qtbot.addWidget(reopened)
    assert len(speed_choices(reopened)) == 4


def feature_boxes(dialog: SettingsDialog) -> dict[str, QCheckBox]:
    controls = dialog.pages["Extraction Method"].controls
    boxes = {}
    for key in ("accurate_stream", "audio_cache", "c2_errors"):
        control = controls[key]
        assert isinstance(control, QCheckBox)
        boxes[key] = control
    return boxes


def test_feature_boxes_of_a_detected_drive_are_the_users_to_change(
    qtbot: QtBot, preferences: Preferences, tmp_path: Path
) -> None:
    preferences.update({"drive/extraction/mode": "secure"})
    record = tmp_path / "drive.cfg"
    chosen: list[tuple[bool, bool, bool]] = []

    def prepare(
        accurate_stream: bool, caches_audio: bool, use_c2: bool
    ) -> tuple[Path, bytes]:
        chosen.append((accurate_stream, caches_audio, use_c2))
        return record, b"saved with the drive\n"

    dialog = SettingsDialog(
        "drive",
        settings=preferences,
        hardware_settings=SecureSettings(align_reads=False, bypass_cache=True),
        prepare_read_features=prepare,
        c2_returned=True,
    )
    qtbot.addWidget(dialog)
    boxes = feature_boxes(dialog)

    # Detection filled the boxes in; as in EAC all three can be changed.
    assert all(box.isEnabled() for box in boxes.values())
    assert boxes["accurate_stream"].isChecked()
    assert boxes["audio_cache"].isChecked()
    assert not boxes["c2_errors"].isChecked()
    assert dialog.findChild(QPushButton, "examine_c2") is None

    boxes["audio_cache"].setChecked(False)
    boxes["c2_errors"].setChecked(True)
    dialog.accept()

    assert chosen == [(True, False, True)]
    assert record.read_bytes() == b"saved with the drive\n"
    # The choices belong to the drive, not to the shared profile.
    assert preferences.get("drive/extraction/c2_errors") is False


def test_unchanged_feature_boxes_write_nothing(
    qtbot: QtBot, preferences: Preferences
) -> None:
    def prepare(*_boxes: bool) -> tuple[Path, bytes]:
        pytest.fail("Nothing was changed")

    dialog = SettingsDialog(
        "drive",
        settings=preferences,
        hardware_settings=SecureSettings(
            align_reads=False, bypass_cache=True, use_c2=True
        ),
        prepare_read_features=prepare,
        c2_returned=True,
    )
    qtbot.addWidget(dialog)
    assert feature_boxes(dialog)["c2_errors"].isChecked()

    dialog.accept()


def test_c2_cannot_be_chosen_on_a_drive_that_does_not_return_it(
    qtbot: QtBot, preferences: Preferences, tmp_path: Path
) -> None:
    preferences.update({"drive/extraction/mode": "secure"})
    dialog = SettingsDialog(
        "drive",
        settings=preferences,
        hardware_settings=SecureSettings(align_reads=False, bypass_cache=True),
        prepare_read_features=lambda *_boxes: (tmp_path / "drive.cfg", b""),
    )
    qtbot.addWidget(dialog)
    boxes = feature_boxes(dialog)

    assert boxes["accurate_stream"].isEnabled() and boxes["audio_cache"].isEnabled()
    assert not boxes["c2_errors"].isEnabled()
    assert not boxes["c2_errors"].isChecked()


def test_feature_boxes_are_locked_until_the_drive_has_a_detection(
    qtbot: QtBot, preferences: Preferences
) -> None:
    preferences.update({"drive/extraction/mode": "secure"})
    dialog = SettingsDialog(
        "drive",
        settings=preferences,
        hardware_settings=SecureSettings(align_reads=False, bypass_cache=True),
    )
    qtbot.addWidget(dialog)

    for box in feature_boxes(dialog).values():
        assert not box.isEnabled()
        assert "Detect Read Features" in box.toolTip()
