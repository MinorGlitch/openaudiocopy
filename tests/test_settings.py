"""Settings edits must be reversible and controls must reflect their dependencies."""

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import cast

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
from openaudiocopy.devices.hardware.detection.model import DriveRecord
from openaudiocopy.preferences import Preferences
from openaudiocopy.preferences.fields import SettingValue
from openaudiocopy.ui.settings import SettingsDialog
from openaudiocopy.ui.settings.drive_sheet import DriveSheet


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

    for name in (
        "secure",
        "paranoid",
        "fast",
        "burst",
        "accurate_stream",
        "audio_cache",
        "c2_errors",
        "disable_cache",
    ):
        assert not controls[name].property("unimplemented")


def test_paranoid_and_fast_are_chosen_like_eacs_modes(
    qtbot: QtBot, preferences: Preferences
) -> None:
    dialog = SettingsDialog("drive", settings=preferences)
    qtbot.addWidget(dialog)
    controls = dialog.pages["Extraction Method"].controls
    paranoid, fast, secure = controls["paranoid"], controls["fast"], controls["secure"]
    disable_cache, stream = controls["disable_cache"], controls["accurate_stream"]
    c2 = controls["c2_errors"]
    assert isinstance(paranoid, QRadioButton) and isinstance(fast, QRadioButton)
    assert isinstance(secure, QRadioButton)

    # Paranoid's own cache box belongs to Paranoid alone.
    assert not disable_cache.isEnabled()
    paranoid.click()
    assert disable_cache.isEnabled() and not stream.isEnabled()
    assert isinstance(disable_cache, QCheckBox)
    disable_cache.setChecked(True)

    # As in EAC, C2 ticks Accurate Stream and keeps it ticked.
    secure.click()
    assert isinstance(c2, QCheckBox) and isinstance(stream, QCheckBox)
    stream.setChecked(False)
    c2.setChecked(True)
    assert stream.isChecked() and not stream.isEnabled()
    c2.setChecked(False)
    assert stream.isEnabled()

    paranoid.click()
    dialog.accept()
    assert preferences.get("drive/extraction/mode") == "paranoid"
    assert preferences.get("drive/extraction/disable_cache") is True

    reopened = SettingsDialog("drive", settings=preferences)
    qtbot.addWidget(reopened)
    fast = reopened.pages["Extraction Method"].controls["fast"]
    assert isinstance(fast, QRadioButton)
    fast.click()
    reopened.accept()
    assert preferences.get("drive/extraction/mode") == "fast"


def test_escape_discards_typed_changes(qtbot: QtBot, preferences: Preferences) -> None:
    dialog = SettingsDialog("database", settings=preferences)
    qtbot.addWidget(dialog)
    line = dialog.pages["Export"].controls["export_line"]

    assert isinstance(line, QLineEdit)

    line.setText("%title%")
    dialog.show()
    qtbot.keyClick(dialog, Qt.Key.Key_Escape)

    assert "database/export_line" not in preferences.snapshot.values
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

    # OAC's Shortcuts page follows EAC's last page, Audio Plugins.
    assert dialog.tabs.tabText(last - 1) == "Audio Plugins"
    assert dialog.tabs.tabText(last) == "Shortcuts"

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


def test_database_options_save_no_proxy_password_unless_one_is_typed(
    qtbot: QtBot, preferences: Preferences
) -> None:
    dialog = SettingsDialog("database", settings=preferences)
    qtbot.addWidget(dialog)

    assert tuple(dialog.pages) == ("Metadata Provider", "Proxy", "Export", "Lyrics")

    dialog.accept()

    assert preferences.get("network/proxy/password") == ""
    assert not preferences.get("network/proxy/enabled")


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
        ("Current", -1),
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
        "drive", settings=preferences, drive=DriveSheet(selectable_speeds=SPEEDS)
    )
    qtbot.addWidget(dialog)

    # The saved 4x request stays selected and is marked: this drive answers
    # it with its lowest speed.
    assert speed_choices(dialog) == [
        ("Current", -1),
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
        "drive", settings=preferences, drive=DriveSheet(selectable_speeds=SPEEDS)
    )
    qtbot.addWidget(reopened)
    assert len(speed_choices(reopened)) == 5


SPEEDS = (1765, 2823, 4234)
# Stands for a saved detection; the sheet reads it only through the drive's
# functions below.
RECORD = cast(DriveRecord, object())


def detected_drive(
    features: SecureSettings,
    prepare: Callable[..., tuple[Path, bytes]],
    *,
    returns_c2: bool,
) -> DriveSheet:
    return DriveSheet(
        detection=RECORD,
        features=lambda _record: features,
        returns_c2=lambda _record: returns_c2,
        prepare_detection=lambda _record, *boxes: prepare(*boxes),
    )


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
        drive=detected_drive(
            SecureSettings(align_reads=False, bypass_cache=True),
            prepare,
            returns_c2=True,
        ),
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
        drive=detected_drive(
            SecureSettings(align_reads=False, bypass_cache=True, use_c2=True),
            prepare,
            returns_c2=True,
        ),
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
        drive=detected_drive(
            SecureSettings(align_reads=False, bypass_cache=True),
            lambda *_boxes: (tmp_path / "drive.cfg", b""),
            returns_c2=False,
        ),
    )
    qtbot.addWidget(dialog)
    boxes = feature_boxes(dialog)

    assert boxes["accurate_stream"].isEnabled() and boxes["audio_cache"].isEnabled()
    assert not boxes["c2_errors"].isEnabled()
    assert not boxes["c2_errors"].isChecked()


def test_only_accurate_stream_is_chosen_before_the_drive_has_a_detection(
    qtbot: QtBot, preferences: Preferences, tmp_path: Path
) -> None:
    preferences.update({"drive/extraction/mode": "secure"})
    saved: list[dict[str, object]] = []

    def prepare_values(values: Mapping[str, SettingValue]) -> tuple[Path, bytes]:
        saved.append(dict(values))
        return tmp_path / "drive-settings.cfg", b"saved\n"

    dialog = SettingsDialog(
        "drive", settings=preferences, drive=DriveSheet(prepare_values=prepare_values)
    )
    qtbot.addWidget(dialog)
    boxes = feature_boxes(dialog)

    # Cache handling needs the cache size detection measures, and C2 is
    # offered once detection finds the drive returns it.
    assert boxes["accurate_stream"].isEnabled()
    for key in ("audio_cache", "c2_errors"):
        assert not boxes[key].isEnabled()
        assert "Detect Read Features" in boxes[key].toolTip()

    # Choosing Burst and back to Secure keeps those two locked.
    method = dialog.pages["Extraction Method"].controls
    burst, secure = method["burst"], method["secure"]
    assert isinstance(burst, QRadioButton) and isinstance(secure, QRadioButton)
    burst.setChecked(True)
    secure.setChecked(True)
    assert boxes["accurate_stream"].isEnabled()
    assert not boxes["audio_cache"].isEnabled()

    boxes["accurate_stream"].setChecked(False)
    dialog.accept()
    assert saved[-1]["drive/extraction/accurate_stream"] is False
    # The drive's own values do not change the general ones.
    assert preferences.get("drive/extraction/accurate_stream") is True
