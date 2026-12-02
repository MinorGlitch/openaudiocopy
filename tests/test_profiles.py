"""Native files must preserve user text and commit complete, validated settings."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from openaudiocopy.preferences import (
    DrivePreset,
    Preferences,
    Profile,
    ProfileStore,
    SettingsSnapshot,
)
from openaudiocopy.preferences.cfg import (
    decode_profile,
    encode_profile,
    load_profile,
    save_profile,
)


def test_literal_templates_unicode_and_drive_assignment_survive_native_storage(
    tmp_path: Path,
) -> None:
    template = '  %artist% / 音楽 # "quoted"\n%title%  '
    profile = Profile(
        "Archive",
        SettingsSnapshot({"naming/scheme": template}),
        (
            DrivePreset(
                "My drive",
                SettingsSnapshot({"drive/offset/read_samples": -30}),
                "drive-123",
            ),
        ),
    )
    destination = tmp_path / "Archive.cfg"
    save_profile(destination, profile)
    loaded = load_profile(destination)

    assert loaded.settings.get("naming/scheme") == template
    assert loaded.settings.resolved() == profile.settings.resolved()
    assert loaded.drives == profile.drives
    assert "[naming]" in destination.read_text()
    assert 'mode = "burst"' in destination.read_text()
    assert not list(tmp_path.glob(".profile-*"))


def test_failed_replace_keeps_disk_and_current_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    preferences = Preferences(tmp_path / "current.cfg")
    preferences.update({"drive/offset/read_samples": 6})
    original = (tmp_path / "current.cfg").read_bytes()

    def fail_replace(source: object, destination: object) -> None:
        raise OSError("Disk replacement failed")

    monkeypatch.setattr(os, "replace", fail_replace)

    with pytest.raises(OSError, match="replacement failed"):
        preferences.update({"drive/offset/read_samples": 102})

    assert preferences.get("drive/offset/read_samples") == 6
    assert (tmp_path / "current.cfg").read_bytes() == original
    assert not list(tmp_path.glob(".profile-*"))


def test_invalid_batch_does_not_apply_earlier_valid_values(tmp_path: Path) -> None:
    preferences = Preferences(tmp_path / "current.cfg")

    with pytest.raises(ValueError):
        preferences.update(
            {"naming/scheme": "changed", "drive/extraction/mode": "unknown"}
        )

    assert preferences.get("naming/scheme") == "%tracknr2% - %title%"
    assert not (tmp_path / "current.cfg").exists()


@pytest.mark.parametrize(
    "tail",
    [
        "[naming]\nscheme = first\nscheme = second\n",
        "[DEFAULT]\nscheme = hidden\n",
        "[drive.extraction]\naccurate_stream = maybe\n",
        "[drive.offset]\nread_samples = 999999999\n",
    ],
)
def test_invalid_native_configuration_is_rejected(tail: str) -> None:
    with pytest.raises(ValueError):
        decode_profile(('[profile]\nversion = 1\nname = "Invalid"\n' + tail).encode())


def test_a_setting_that_no_longer_exists_is_left_out() -> None:
    profile = decode_profile(
        b'[profile]\nversion = 1\nname = "Old"\n[naming]\nunknown_legacy_blob = x\n'
    )
    assert "naming/unknown_legacy_blob" not in profile.settings.values


def test_unknown_version_is_not_reinterpreted() -> None:
    data = encode_profile(Profile("Future")).replace(b"version = 1", b"version = 2")

    with pytest.raises(ValueError, match="version"):
        decode_profile(data)


def test_named_profiles_are_independent_and_use_native_files(tmp_path: Path) -> None:
    preferences = Preferences(tmp_path / "current.cfg")
    store = ProfileStore(tmp_path / "profiles", preferences)
    preferences.update({"drive/offset/read_samples": 6})
    store.save("Drive A")
    preferences.update({"drive/offset/read_samples": 102})
    store.save("Drive B")
    store.load("Drive A")

    assert preferences.get("drive/offset/read_samples") == 6
    assert store.names() == ["Drive A", "Drive B"]

    with pytest.raises(ValueError, match="capitalization"):
        store.save("drive a")

    assert (tmp_path / "profiles" / "Drive A.cfg").is_file()

    store.delete("Drive B")
    store.load(None)

    assert preferences.get("drive/offset/read_samples") == 0


def test_named_profiles_neither_save_nor_replace_account_details(
    tmp_path: Path,
) -> None:
    preferences = Preferences(tmp_path / "current.cfg")
    store = ProfileStore(tmp_path / "profiles", preferences)
    accounts = {
        "metadata/gd3/username": "gd3-user",
        "metadata/gd3/password": "gd3-secret",
        "network/proxy/username": "proxy-user",
        "network/proxy/password": "proxy-secret",
    }
    preferences.update({**accounts, "drive/offset/read_samples": 6})
    store.save("Shared")

    saved = (tmp_path / "profiles" / "Shared.cfg").read_text()
    for value in accounts.values():
        assert value not in saved

    preferences.update(
        {
            "metadata/gd3/password": "changed-secret",
            "drive/offset/read_samples": 102,
        }
    )
    store.load("Shared")
    assert preferences.get("drive/offset/read_samples") == 6
    assert preferences.get("metadata/gd3/username") == "gd3-user"
    assert preferences.get("metadata/gd3/password") == "changed-secret"
    assert preferences.get("network/proxy/password") == "proxy-secret"

    store.load(None)
    assert preferences.get("drive/offset/read_samples") == 0
    assert preferences.get("metadata/gd3/password") == "changed-secret"


@pytest.mark.parametrize(
    "name", ["../escape", "a/b", "a\\b", "CON", "NUL.cfg", "trailing.", " spaced"]
)
def test_profile_names_cannot_escape_or_create_nonportable_files(
    tmp_path: Path, name: str
) -> None:
    store = ProfileStore(tmp_path, Preferences())

    with pytest.raises(ValueError):
        store.save(name)


@pytest.mark.process
def test_preferences_import_without_qt() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import openaudiocopy.preferences; import sys; "
            "assert 'PySide6' not in sys.modules",
        ],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
