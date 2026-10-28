"""Translate supported EAC relative paths into native album folders/basenames."""

from pathlib import PureWindowsPath

from openaudiocopy.core.models.naming import NamingMetadata, NamingSettings
from openaudiocopy.core.models.output import AlbumMetadata
from openaudiocopy.core.planning.naming import album_values, folder_parts, render


def split_naming_scheme(template: str) -> tuple[str, str]:
    if PureWindowsPath(template).drive:
        raise ValueError("The naming scheme cannot select a drive or network share")
    parts = template.replace("\\", "/").split("/")
    if any(not part or part.strip() in (".", "..") for part in parts):
        raise ValueError(
            "The naming scheme needs relative named folders and a filename"
        )
    folder = "/".join(parts[:-1])
    filename = parts[-1]
    settings = NamingSettings(track=filename, folder=folder)
    album = album_values(AlbumMetadata("Album", "Artist"), NamingMetadata(), 1)
    fields = album | {
        "title": "Track",
        "artist": "Artist",
        "composer": "Composer",
        "tracknr1": "1",
        "tracknr2": "01",
        "tracknr3": "001",
        "lengthmin": "01",
        "lengthsec": "00",
    }
    # Use the planner's token/path rules so accepted imports can be planned.
    folder_parts(settings, album)
    render(filename, fields, settings)
    return folder, filename
