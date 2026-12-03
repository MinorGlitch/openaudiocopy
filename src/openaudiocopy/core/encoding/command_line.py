"""Command lines for a user's own encoder, with EAC's placeholders.

A template such as ``-V 2 --tt "%title%" %source% %dest%`` becomes the
encoder's arguments. Placeholders are case-insensitive and ``%%`` is a
percent sign. Text between a pair of condition markers (``%ishigh%`` …
``%ishigh%``) is kept only when that condition holds; text between several
open pairs is kept when any of them holds, as in EAC.

The template is split into arguments before values are put in, so a title
with spaces or quotes stays one argument and is never read as options. Double
quotes group text into one argument and are removed, as a command shell would
do. OAC starts the encoder without a shell, so values keep their quotes.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field

# Values from the album and track, filled in by the caller.
VALUE_FIELDS = (
    "title",
    "artist",
    "composer",
    "genre",
    "year",
    "cddbid",
    "comment",
    "tracknr1",
    "tracknr2",
    "tracknr3",
    "totalcds",
    "cdnumber",
    "numtracks",
    "trackcrc",
    "albumtitle",
    "albumartist",
    "albumcomposer",
    "albuminterpret",
    "lyrics",
    "lyricsfile",
    "coverfile",
    "bitrate",
)
PATH_FIELDS = ("source", "dest", "original")
CONDITIONS = ("ishigh", "islow", "haslyrics", "hascover", "crcenabled")
# %tracknr% is EAC's other name for %tracknr2%.
ALIASES = {"tracknr": "tracknr2"}
PLACEHOLDERS = (*VALUE_FIELDS, *PATH_FIELDS, *CONDITIONS, *ALIASES)

# EAC's older two-character placeholders, still found in old profiles.
LEGACY = {
    "A": "artist",
    "B": "trackcrc",
    "C": "crcenabled",
    "D": "dest",
    "E": "comment",
    "F": "cddbid",
    "G": "albumtitle",
    "H": "ishigh",
    "I": "coverfile",
    "J": "hascover",
    "L": "islow",
    "M": "genre",
    "N": "tracknr",
    "O": "original",
    "R": "bitrate",
    "S": "source",
    "T": "title",
    "V": "albumartist",
    "X": "numtracks",
    "Y": "year",
}

TOKEN = re.compile(r"%([a-z0-9]*)%", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class CommandValues:
    """What one encoder run puts into its template."""

    source: str
    destination: str
    # The final file's name, without the temporary name it is written under.
    original: str
    fields: Mapping[str, str] = field(default_factory=dict)
    high_quality: bool = True
    crc: bool = False
    lyrics: bool = False
    cover: bool = False


def _tokens(template: str) -> list[str | tuple[str]]:
    """Literal characters and (placeholder,) items; unknown ones are refused."""
    items: list[str | tuple[str]] = []
    position = 0
    while position < len(template):
        if template[position] != "%":
            items.append(template[position])
            position += 1
            continue
        match = TOKEN.match(template, position)
        if match is None:
            raise ValueError(
                f"Invalid replacement tag found at position {position + 1}: "
                "a % needs a closing %, or %% for a percent sign"
            )
        name = match[1].lower()
        if name == "":
            items.append("%")
        elif name in PLACEHOLDERS:
            items.append((name,))
        else:
            raise ValueError(f"Invalid replacement tag found: %{match[1]}%")
        position = match.end()
    return items


def check_template(template: str) -> None:
    """Refuse unknown placeholders and condition markers left open."""
    if "\0" in template or len(template) > 4096:
        raise ValueError("The command line is too long or contains a null character")
    open_conditions: set[str] = set()
    for item in _tokens(template):
        if isinstance(item, tuple) and item[0] in CONDITIONS:
            open_conditions ^= {item[0]}
    if open_conditions:
        names = ", ".join(f"%{name}%" for name in sorted(open_conditions))
        raise ValueError(f"Close each condition with a second marker: {names}")


def convert_legacy(template: str) -> str:
    """Rewrite EAC's older %S/%D style placeholders, as EAC does on loading.

    A template that already uses one of the current placeholders is kept.
    """
    if any(
        match[1].lower() in PLACEHOLDERS and match[1] != ""
        for match in TOKEN.finditer(template)
    ):
        return template

    def modern(match: re.Match[str]) -> str:
        letter = match[1]
        if letter == "%":
            return "%%"
        name = LEGACY.get(letter.upper())
        if name is None:
            raise ValueError(f"Unknown placeholder %{letter} in an older command")
        return f"%{name}%"

    return re.sub(r"%(.)", modern, template, flags=re.DOTALL)


def expand(template: str, values: CommandValues) -> tuple[str, ...]:
    """The encoder's arguments for one run."""
    check_template(template)
    states = {
        "ishigh": values.high_quality,
        "islow": not values.high_quality,
        "haslyrics": values.lyrics,
        "hascover": values.cover,
        "crcenabled": values.crc,
    }
    paths = {
        "source": values.source,
        "dest": values.destination,
        "original": values.original,
    }
    open_conditions: set[str] = set()
    arguments: list[str] = []
    current: list[str] = []
    started = False
    quoted = False

    def included() -> bool:
        return not open_conditions or any(states[c] for c in open_conditions)

    for item in _tokens(template):
        if isinstance(item, tuple):
            name = ALIASES.get(item[0], item[0])
            if name in CONDITIONS:
                open_conditions ^= {name}
                continue
            if not included():
                continue
            text = paths[name] if name in paths else values.fields.get(name, "")
            current.append(text)
            started = started or bool(text)
            continue
        if not included():
            continue
        if item == '"':
            quoted = not quoted
            started = True
        elif item.isspace() and not quoted:
            if started:
                arguments.append("".join(current))
            current, started = [], False
        else:
            current.append(item)
            started = True
    if quoted:
        raise ValueError("The command line has an unclosed double quote")
    if started:
        arguments.append("".join(current))
    return tuple(arguments)
