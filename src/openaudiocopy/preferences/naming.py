"""Translate saved naming preferences into native planner settings."""

from openaudiocopy.core.models.naming import NamingMetadata, NamingSettings
from openaudiocopy.core.models.output import AlbumMetadata
from openaudiocopy.core.planning.naming import (
    album_values,
    check_replacements,
    check_scheme,
    folder_parts,
    render,
    split_scheme,
)

from .model import SettingsSource

# The Character Replacements page's keys for each character a filename
# cannot hold, in the page's order.
REPLACED_CHARACTERS = (
    ('"', "quote"),
    ("\\", "backslash"),
    ("/", "slash"),
    (":", "colon"),
    ("?", "question"),
    ("*", "asterisk"),
    ("<", "less"),
    (">", "greater"),
    ("|", "bar"),
)
CUSTOM_REPLACEMENTS = 3


def character_replacements(settings: SettingsSource) -> tuple[tuple[str, str], ...]:
    """The saved Character Replacements; empty custom slots are left out."""
    pairs = [
        (character, str(settings.get(f"naming/replace/{name}")))
        for character, name in REPLACED_CHARACTERS
    ]
    for slot in range(1, CUSTOM_REPLACEMENTS + 1):
        character = str(settings.get(f"naming/replace/custom{slot}_character"))
        if character:
            text = str(settings.get(f"naming/replace/custom{slot}_text"))
            pairs.append((character, text))
    return tuple(pairs)


def naming_settings(
    settings: SettingsSource, *, various_artists: bool = False
) -> NamingSettings:
    use_various = various_artists and bool(settings.get("naming/use_various_scheme"))
    key = "naming/various_scheme" if use_various else "naming/scheme"
    folder = (
        "naming/various_folder"
        if use_various and settings.get("naming/use_various_folder")
        else "naming/folder"
    )
    # Folders written in the scheme go below the album folder.
    scheme_folder, track = split_scheme(str(settings.get(key)))
    folders = (str(settings.get(folder)), scheme_folder)
    return NamingSettings(
        track=track,
        folder="/".join(part for part in folders if part),
        image=str(settings.get("naming/image")),
        cue=str(settings.get("naming/cue")),
        replace_spaces=bool(settings.get("naming/replace_spaces")),
        replacements=character_replacements(settings),
    )


def check_naming(settings: SettingsSource) -> None:
    """Refuse names extraction could not use, when OK is pressed, as EAC does."""
    schemes = [("Naming scheme", "naming/scheme")]
    if settings.get("naming/use_various_scheme"):
        schemes.append(("Various artist naming scheme", "naming/various_scheme"))
    for label, key in schemes:
        try:
            check_scheme(str(settings.get(key)))
        except ValueError as error:
            raise ValueError(f"{label}: {error}") from error

    replacements = character_replacements(settings)
    check_replacements(
        replacements, custom=len(replacements) - len(REPLACED_CHARACTERS)
    )

    # The album folders, with each scheme's own folders, and the image and
    # CUE names must also make valid names for an example album.
    values = album_values(AlbumMetadata("Album", "Artist"), NamingMetadata(), 12)
    for label, various in (
        ("Album folder", False),
        ("Various artists folder", True),
    ):
        naming = naming_settings(settings, various_artists=various)
        try:
            folder_parts(naming, values)
        except ValueError as error:
            raise ValueError(f"{label}: {error}") from error
    naming = naming_settings(settings)
    for label, template in (
        ("Image filename", naming.image),
        ("Track CUE filename", naming.cue),
    ):
        try:
            render(template, values, naming)
        except ValueError as error:
            raise ValueError(f"{label}: {error}") from error
