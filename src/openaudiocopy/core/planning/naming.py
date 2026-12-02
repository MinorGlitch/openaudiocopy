"""Resolve portable names once, before audio reads or filesystem publication."""

import re
import unicodedata
from collections.abc import Mapping

from openaudiocopy.core.models.naming import NamingMetadata, NamingSettings
from openaudiocopy.core.models.output import AlbumMetadata

# EAC's default replacements for characters a filename cannot hold.
EAC_FILENAME_REPLACEMENTS = str.maketrans(
    {
        '"': "''",
        "\\": "-",
        "/": ",",
        ":": "-",
        "*": "x",
        "?": "",
        "<": "[",
        ">": "]",
        "|": "!",
    }
)
UNKNOWN_ARTIST = "Unknown Artist"
UNKNOWN_TITLE = "Unknown Title"

TOKEN = re.compile(r"%([a-z][a-z0-9]*)%")
RESERVED = re.compile(
    r"^(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)", re.IGNORECASE
)


def component(value: str, *, replace_spaces: bool = False) -> str:
    value = unicodedata.normalize("NFC", value)
    value = "".join(
        c if c.isprintable() and c not in '<>:"/\\|?*' else "_" for c in value
    )
    value = value.strip(" .") or "Untitled"
    if RESERVED.match(value):
        value = "_" + value
    if replace_spaces:
        value = value.replace(" ", "_")
    return value.encode("utf-8")[:192].decode("utf-8", errors="ignore").rstrip(" .")


def log_name(performer: str, title: str, *, replace_spaces: bool = False) -> str:
    """EAC's log name, "<artist> - <album>", with its character replacements."""
    artist = (performer.strip() or UNKNOWN_ARTIST).translate(EAC_FILENAME_REPLACEMENTS)
    album = (title.strip() or UNKNOWN_TITLE).translate(EAC_FILENAME_REPLACEMENTS)
    return component(f"{artist} - {album}", replace_spaces=replace_spaces)


def cue_values(values: Mapping[str, str]) -> dict[str, str]:
    """Naming values for a CUE sheet's name, with EAC's character replacements.

    EAC names a sheet after the album title; an empty title is "Unknown Title",
    as in the log's name.
    """
    named = dict(values)
    named["albumtitle"] = values["albumtitle"].strip() or UNKNOWN_TITLE
    return {
        key: value.translate(EAC_FILENAME_REPLACEMENTS) for key, value in named.items()
    }


def render(template: str, values: Mapping[str, str], settings: NamingSettings) -> str:
    if not isinstance(template, str) or not template.strip() or len(template) > 1024:
        raise ValueError("A naming template must contain 1–1024 characters")
    if "/" in template or "\\" in template or template.strip() in (".", ".."):
        raise ValueError("Use the album folder template for directories")
    missing = set(TOKEN.findall(template)) - values.keys()
    if missing or "%" in TOKEN.sub("", template):
        raise ValueError(
            "Unknown or malformed naming token: " + ", ".join(sorted(missing))
        )
    result = TOKEN.sub(
        lambda match: component(values[match[1]]) if values[match[1]] else "", template
    )
    return component(result, replace_spaces=settings.replace_spaces)


def album_values(
    album: AlbumMetadata, metadata: NamingMetadata, tracks: int
) -> dict[str, str]:
    return {
        "albumtitle": album.title,
        "albumartist": album.performer,
        "year": metadata.year,
        "genre": metadata.genre,
        "comment": metadata.comment,
        "albumcomposer": metadata.composer,
        "albuminterpret": metadata.performer,
        "cdnumber": str(metadata.disc_number)
        if metadata.disc_number is not None
        else "",
        "totalcds": str(metadata.disc_count) if metadata.disc_count is not None else "",
        "numtracks": str(tracks),
        "cddbtype": metadata.category,
        "cddbid": metadata.disc_id,
    }


def folder_parts(
    settings: NamingSettings, values: Mapping[str, str]
) -> tuple[str, ...]:
    if not settings.folder:
        return ()
    template = settings.folder.replace("\\", "/")
    parts = template.split("/")
    if len(parts) > 4 or any(
        not part or part.strip() in (".", "..") or ":" in part for part in parts
    ):
        raise ValueError(
            "Album folder must be a relative path of up to four named folders"
        )
    result = tuple(render(part, values, settings) for part in parts)
    if sum(len(part.encode("utf-8")) + 1 for part in result) > 480:
        raise ValueError("Album folder path is too long")
    return result
