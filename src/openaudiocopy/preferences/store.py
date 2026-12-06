"""Named native profiles. No import payload or prototype storage is retained."""

import unicodedata
from dataclasses import replace
from pathlib import Path

from .cfg import load_profile, save_profile
from .model import DrivePreset, Preferences, Profile, SettingsSnapshot
from .schema import FIELDS

ACCOUNT_KEYS = tuple(key for key, field in FIELDS.items() if field.account)


def without_accounts(settings: SettingsSnapshot) -> SettingsSnapshot:
    """The settings a named profile keeps: everything but account details."""
    return settings.with_changes({key: FIELDS[key].default for key in ACCOUNT_KEYS})


def profile_filename(name: str) -> str:
    name = unicodedata.normalize("NFC", name)
    reserved = {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }

    if (
        not name
        or len(name) > 100
        or name != name.strip()
        or name.startswith(".")
        or name.endswith(".")
        or any(ord(c) < 32 or c in '<>:"/\\|?*' for c in name)
        or name.split(".")[0].upper() in reserved
    ):
        raise ValueError("Use a profile name valid on macOS, Windows and Linux")

    return name + ".cfg"


class ProfileStore:
    def __init__(self, directory: Path, preferences: Preferences) -> None:
        self.directory = directory
        self.preferences = preferences

    def names(self) -> list[str]:
        return sorted(
            path.stem for path in self.directory.glob("*.cfg") if not path.is_symlink()
        )

    def _path(self, name: str) -> Path:
        name = unicodedata.normalize("NFC", name)
        filename = profile_filename(name)
        collisions = [
            existing
            for existing in self.names()
            if existing.casefold() == name.casefold() and existing != name
        ]
        if collisions:
            raise ValueError(
                "A profile already uses that name with different capitalization"
            )

        path = self.directory / filename
        if path.is_symlink():
            raise ValueError("Profile links are not supported")

        return path

    def save(self, name: str, drives: tuple[DrivePreset, ...] | None = None) -> None:
        """Save the current settings as a profile, with these drive presets."""
        self.put(
            Profile(
                name,
                self.preferences.snapshot,
                drives if drives is not None else self.preferences.drives,
                self.preferences.output_presets,
            )
        )

    def put(self, profile: Profile) -> None:
        profile = replace(
            profile,
            name=unicodedata.normalize("NFC", profile.name),
            settings=without_accounts(profile.settings),
        )
        save_profile(self._path(profile.name), profile)

    def load(self, name: str | None) -> None:
        profile = Profile("Current") if name is None else load_profile(self._path(name))

        accounts = {key: self.preferences.get(key) for key in ACCOUNT_KEYS}
        self.preferences.replace(
            replace(profile, settings=profile.settings.with_changes(accounts))
        )

    def delete(self, name: str) -> None:
        self._path(name).unlink()
