"""Translate saved naming preferences into native planner settings."""

from openaudiocopy.core.models.naming import NamingSettings

from .model import SettingsSnapshot


def naming_settings(
    settings: SettingsSnapshot, *, various_artists: bool = False
) -> NamingSettings:
    use_various = various_artists and bool(settings.get("naming/use_various_scheme"))
    key = "naming/various_scheme" if use_various else "naming/scheme"
    folder = (
        "naming/various_folder"
        if use_various and settings.get("naming/use_various_folder")
        else "naming/folder"
    )
    return NamingSettings(
        track=str(settings.get(key)),
        folder=str(settings.get(folder)),
        image=str(settings.get("naming/image")),
        cue=str(settings.get("naming/cue")),
        replace_spaces=bool(settings.get("naming/replace_spaces")),
    )
