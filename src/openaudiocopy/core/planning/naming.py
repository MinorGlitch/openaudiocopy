"""Resolve portable names once, before audio reads or filesystem publication."""

import re
import unicodedata
from collections.abc import Mapping
from pathlib import PureWindowsPath

from openaudiocopy.core.models.naming import (
    DEFAULT_REPLACEMENTS,
    FORBIDDEN_CHARACTERS,
    NamingMetadata,
    NamingSettings,
)
from openaudiocopy.core.models.output import AlbumMetadata

UNKNOWN_ARTIST = "Unknown Artist"
UNKNOWN_TITLE = "Unknown Title"

# A field such as %title%, or %% for a literal percent sign, as in EAC.
TOKEN = re.compile(r"%([a-z][a-z0-9]*)?%")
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


# Track title, or a track number, tells the tracks' files apart.
TRACK_IDENTIFYING = ("title", "tracknr1", "tracknr2", "tracknr3")
TRACK_FIELDS = (
    "title",
    "artist",
    "composer",
    "tracknr1",
    "tracknr2",
    "tracknr3",
    "lengthmin",
    "lengthsec",
)
ALBUM_FIELDS = (
    "albumtitle",
    "albumartist",
    "year",
    "genre",
    "comment",
    "albumcomposer",
    "albuminterpret",
    "cdnumber",
    "totalcds",
    "numtracks",
    "cddbtype",
    "cddbid",
)
MAX_FOLDERS = 8


def replace_characters(
    value: str, replacements: tuple[tuple[str, str], ...] = DEFAULT_REPLACEMENTS
) -> str:
    """Replace each listed character with its text, as EAC's table does."""
    return value.translate(str.maketrans(dict(replacements)))


INVALID_REPLACEMENT = (
    "Invalid replacement character!\n\n"
    'The characters ", \\, /, :, ?, *, <, > and | may not be used.'
)


def check_replacements(
    replacements: tuple[tuple[str, str], ...], *, custom: int = 0
) -> None:
    """Refuse a table that would put a forbidden character into a name.

    The last `custom` pairs are the user's own, whose characters must not be
    ones the table already replaces.
    """
    for position, (character, text) in enumerate(replacements):
        if len(character) != 1:
            raise ValueError("Each replaced character must be a single character")
        own = position >= len(replacements) - custom
        if any(c in FORBIDDEN_CHARACTERS for c in text) or (
            own and character in FORBIDDEN_CHARACTERS
        ):
            raise ValueError(INVALID_REPLACEMENT)


def log_name(
    performer: str,
    title: str,
    *,
    replace_spaces: bool = False,
    replacements: tuple[tuple[str, str], ...] = DEFAULT_REPLACEMENTS,
) -> str:
    """EAC's log name, "<artist> - <album>", with its character replacements."""
    artist = replace_characters(performer.strip() or UNKNOWN_ARTIST, replacements)
    album = replace_characters(title.strip() or UNKNOWN_TITLE, replacements)
    return component(f"{artist} - {album}", replace_spaces=replace_spaces)


def cue_values(values: Mapping[str, str]) -> dict[str, str]:
    """Naming values for a CUE sheet's name.

    EAC names a sheet after the album title; an empty title is "Unknown Title",
    as in the log's name.
    """
    named = dict(values)
    named["albumtitle"] = values["albumtitle"].strip() or UNKNOWN_TITLE
    return named


def fields(template: str) -> set[str]:
    """The naming fields a template uses; %% is a percent sign, not a field."""
    return {name for name in TOKEN.findall(template) if name}


def split_scheme(template: str) -> tuple[str, str]:
    """A naming scheme's subfolders and filename; a backslash starts a folder.

    As in EAC, "%albumartist%\\%albumtitle%\\%tracknr2% - %title%" writes
    each track into an artist and album folder below the chosen folder.
    """
    parts = template.replace("\\", "/").split("/")
    return "/".join(parts[:-1]), parts[-1]


def check_scheme(template: str) -> None:
    """Refuse a naming scheme EAC would refuse, before anything is read.

    The scheme names each track's file and may start with relative folders,
    which use album fields because every track of the album shares them.
    """
    if not template.strip():
        raise ValueError("The naming scheme is empty")
    if PureWindowsPath(template).drive or template[0] in "\\/":
        raise ValueError(
            "The naming scheme cannot start at an absolute position, such as "
            "a drive or the top folder"
        )
    unknown = fields(template) - {*TRACK_FIELDS, *ALBUM_FIELDS}
    if unknown:
        names = ", ".join(f"%{name}%" for name in sorted(unknown))
        raise ValueError(f"Unknown naming field: {names}")
    text = TOKEN.sub("", template)
    if "%" in text:
        raise ValueError("A naming field is missing its closing %")
    illegal = sorted({c for c in text if c in '":*?<>|' or not c.isprintable()})
    if illegal:
        raise ValueError("Illegal characters in filename: " + " ".join(illegal))

    folder, filename = split_scheme(template)
    parts = [*folder.split("/"), filename] if folder else [filename]
    if any(not part.strip() or part.strip() in (".", "..") for part in parts):
        raise ValueError("Each folder and the filename in the scheme need a name")
    if len(parts) - 1 > MAX_FOLDERS:
        raise ValueError(f"The naming scheme can make at most {MAX_FOLDERS} folders")
    track_folders = fields(folder) & set(TRACK_FIELDS)
    if track_folders:
        names = ", ".join(f"%{name}%" for name in sorted(track_folders))
        raise ValueError(
            "Folders in the naming scheme are shared by the whole album and "
            f"can use album fields only, not {names}"
        )
    if not fields(filename) & set(TRACK_IDENTIFYING):
        raise ValueError(
            "The filename needs the track title or a track number, such as "
            "%title% or %tracknr2%"
        )


def render(template: str, values: Mapping[str, str], settings: NamingSettings) -> str:
    if not isinstance(template, str) or not template.strip() or len(template) > 1024:
        raise ValueError("A naming template must contain 1–1024 characters")
    if "/" in template or "\\" in template or template.strip() in (".", ".."):
        raise ValueError("Use the album folder template for directories")
    missing = fields(template) - values.keys()
    if missing or "%" in TOKEN.sub("", template):
        raise ValueError(
            "Unknown or malformed naming token: " + ", ".join(sorted(missing))
        )

    def field(match: re.Match[str]) -> str:
        if match[1] is None:
            return "%"
        value = values[match[1]]
        if not value:
            return ""
        return component(replace_characters(value, settings.replacements))

    result = TOKEN.sub(field, template)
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
    if len(parts) > MAX_FOLDERS or any(
        not part or part.strip() in (".", "..") or ":" in part for part in parts
    ):
        raise ValueError(
            f"Album folder must be a relative path of up to {MAX_FOLDERS} named folders"
        )
    result = tuple(render(part, values, settings) for part in parts)
    if sum(len(part.encode("utf-8")) + 1 for part in result) > 480:
        raise ValueError("Album folder path is too long")
    return result
