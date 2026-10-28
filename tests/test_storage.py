"""Use host directories without saving machine-specific defaults in profiles."""

from pathlib import Path

import pytest
from PySide6.QtCore import QStandardPaths
from PySide6.QtWidgets import QLineEdit
from pytestqt.qtbot import QtBot

from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.settings import SettingsDialog
from openaudiocopy.ui.storage import default_directory, preference_directory


@pytest.fixture
def platform_locations(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> dict[QStandardPaths.StandardLocation, Path]:
    locations = {
        QStandardPaths.StandardLocation.MusicLocation: tmp_path / "My Music 音楽",
        QStandardPaths.StandardLocation.AppLocalDataLocation: tmp_path / "app data",
        QStandardPaths.StandardLocation.CacheLocation: tmp_path / "cache",
    }
    monkeypatch.setattr(
        QStandardPaths, "writableLocation", lambda location: str(locations[location])
    )
    return locations


def test_directory_defaults_follow_the_os_and_create_nothing(
    platform_locations: dict[QStandardPaths.StandardLocation, Path],
) -> None:
    locations = QStandardPaths.StandardLocation
    music = platform_locations[locations.MusicLocation]
    data = platform_locations[locations.AppLocalDataLocation]
    cache = platform_locations[locations.CacheLocation]

    assert default_directory("directories/path") == music
    assert default_directory("editor/general/undo_path") == data / "editor/undo"
    assert default_directory("editor/general/temporary_path") == cache / "editor"
    assert default_directory("metadata/local/path") == data / "freedb"
    assert all(not directory.exists() for directory in platform_locations.values())


@pytest.mark.parametrize("value", ["", "   ", "C:\\", "relative/folder"])
def test_empty_or_unusable_preferences_fall_back_to_music(
    value: str,
    platform_locations: dict[QStandardPaths.StandardLocation, Path],
) -> None:
    settings = Preferences()
    settings.update({"directories/path": value})

    expected = platform_locations[QStandardPaths.StandardLocation.MusicLocation]
    assert preference_directory(settings, "directories/path") == expected
    assert settings.get("directories/path") == value


def test_native_root_uses_default_but_offline_custom_paths_are_preserved(
    tmp_path: Path,
    platform_locations: dict[QStandardPaths.StandardLocation, Path],
) -> None:
    settings = Preferences()
    settings.update({"directories/path": tmp_path.anchor})
    expected = platform_locations[QStandardPaths.StandardLocation.MusicLocation]
    assert preference_directory(settings, "directories/path") == expected

    custom = tmp_path / "offline disk" / "rips"
    settings.update({"directories/path": str(custom)})
    assert preference_directory(settings, "directories/path") == custom


def test_settings_show_local_default_without_persisting_it_until_acceptance(
    qtbot: QtBot,
    tmp_path: Path,
    platform_locations: dict[QStandardPaths.StandardLocation, Path],
) -> None:
    settings = Preferences(tmp_path / "current.cfg")
    settings.update({"directories/path": "C:\\"})
    before = settings.path.read_bytes() if settings.path is not None else b""
    expected = platform_locations[QStandardPaths.StandardLocation.MusicLocation]

    dialog = SettingsDialog("eac", settings=settings)
    qtbot.addWidget(dialog)
    control = dialog.pages["Directories"].controls["path"]
    assert isinstance(control, QLineEdit)
    assert control.text() == str(expected)
    assert dialog.windowTitle() == "OAC Options"
    dialog.reject()

    assert settings.path is not None and settings.path.read_bytes() == before
    accepted = SettingsDialog("eac", settings=settings)
    qtbot.addWidget(accepted)
    accepted.accept()
    assert Preferences(settings.path).get("directories/path") == ""
