"""Bounded GNUDB protocol 6 responses and server-assigned record identifiers."""

import re
from dataclasses import dataclass

from openaudiocopy.core.identifiers import cddb_id
from openaudiocopy.core.models.disc import DiscLayout, TrackKind
from openaudiocopy.external.http import TransportError

MAX_RESPONSE_BYTES = 512 * 1024
MAX_MATCHES = 100
MAX_FIELD_CHARS = 16_384
CATEGORIES = frozenset(
    (
        "blues",
        "classical",
        "country",
        "data",
        "folk",
        "jazz",
        "misc",
        "newage",
        "reggae",
        "rock",
        "soundtrack",
    )
)


@dataclass(frozen=True, slots=True)
class Match:
    category: str
    identifier: str
    title: str
    exact: bool

    def __post_init__(self) -> None:
        if self.category not in CATEGORIES or not re.fullmatch(
            r"[0-9a-f]{8}", self.identifier
        ):
            raise ValueError("Invalid GNUDB record identifier")
        if len(self.title) > MAX_FIELD_CHARS or "\0" in self.title:
            raise ValueError("Invalid GNUDB title")


@dataclass(frozen=True, slots=True)
class DiscToc:
    """What GNUDB knows a disc by: its disc ID, track offsets and length."""

    identifier: int
    # Each track's start in frames, with the 150-frame lead-in.
    offsets: tuple[int, ...]
    # The absolute lead-out in whole seconds, not the difference from track 1
    # used inside the historical CDDB identifier.
    seconds: int


def disc_toc(layout: DiscLayout) -> DiscToc:
    if tuple(track.number for track in layout.tracks) != tuple(
        range(1, len(layout.tracks) + 1)
    ):
        raise ValueError("GNUDB requires a complete disc TOC starting at track 1")
    if not any(track.kind == TrackKind.AUDIO for track in layout.tracks):
        raise ValueError("Metadata lookup requires audio tracks")

    return DiscToc(
        identifier=cddb_id(layout),
        offsets=tuple(track.start + 150 for track in layout.tracks),
        seconds=(layout.lead_out + 150) // 75,
    )


def query_command(layout: DiscLayout) -> str:
    toc = disc_toc(layout)
    offsets = " ".join(str(offset) for offset in toc.offsets)
    return f"cddb query {toc.identifier:08x} {len(toc.offsets)} {offsets} {toc.seconds}"


def response_lines(data: bytes) -> tuple[int, str, list[str]]:
    if not data or len(data) > MAX_RESPONSE_BYTES:
        raise ValueError("GNUDB response exceeds the supported size")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError("GNUDB protocol 6 response is not UTF-8") from error
    if "\0" in text:
        raise ValueError("GNUDB response contains a null character")

    lines = text.splitlines()
    if len(lines) > 4096 or any(len(line) > MAX_FIELD_CHARS for line in lines):
        raise ValueError("GNUDB response exceeds the supported field limits")
    header = re.fullmatch(r"([0-9]{3}) (.*)", lines[0])
    if header is None:
        raise ValueError("Invalid GNUDB response status")
    return int(header[1]), header[2], lines[1:]


def multiline(lines: list[str]) -> list[str]:
    if not lines or lines[-1] != "." or "." in lines[:-1]:
        raise ValueError("Incomplete GNUDB response")
    return [line[1:] if line.startswith("..") else line for line in lines[:-1]]


def _match(line: str, *, exact: bool) -> Match:
    parts = line.split(" ", 2)
    if len(parts) != 3:
        raise ValueError("Invalid GNUDB match")
    return Match(parts[0], parts[1].lower(), parts[2], exact)


def parse_matches(data: bytes) -> tuple[Match, ...]:
    code, header, lines = response_lines(data)
    if code == 202:
        if lines:
            raise ValueError("Unexpected data after absent GNUDB result")
        return ()
    if code == 200:
        if lines:
            raise ValueError("Unexpected data after single GNUDB result")
        return (_match(header, exact=True),)
    if code not in (210, 211):
        raise TransportError("GNUDB could not complete the lookup")

    rows = multiline(lines)
    if len(rows) > MAX_MATCHES:
        raise ValueError("GNUDB returned too many matches")
    matches = [_match(line, exact=code == 210) for line in rows]
    seen = set()
    result = []
    for match in matches:
        key = (match.category, match.identifier)
        if key not in seen:
            result.append(match)
            seen.add(key)
    return tuple(result)


def decode_field(value: str) -> str:
    # Decode after joining continuation fields: the escape itself can straddle
    # two physical lines. Unknown escapes remain literal text.
    return re.sub(
        r"\\([nt\\])", lambda m: {"n": "\n", "t": "\t", "\\": "\\"}[m[1]], value
    )
