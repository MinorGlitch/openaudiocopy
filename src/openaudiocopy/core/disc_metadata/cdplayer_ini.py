"""Windows CD Player's CDPLAYER.INI: its disc key and its entries.

Each disc is a section named by the CD Player's disc key in hexadecimal. EAC
writes `artist=`, `title=`, `numtracks=` and one numbered key per track title,
and replaces those keys one by one inside an existing section. Other sections,
keys and lines stay as they are.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum

# Windows CD Player counted at most 99 tracks.
MAX_TRACKS = 99
# Bound the file read into memory; real files hold a few kilobytes per disc.
MAX_FILE_BYTES = 16 * 1024 * 1024
FRAMES_PER_SECOND = 75
LEAD_IN = 150


@dataclass(frozen=True, slots=True)
class CdPlayerEntry:
    artist: str
    title: str
    # Titles in table-of-contents order: key 0 is the disc's first track.
    tracks: tuple[str, ...]


class IniEncoding(StrEnum):
    """The file encodings the Windows profile functions read."""

    UTF16 = "utf-16"
    UTF8 = "utf-8"
    ANSI = "cp1252"


def _msf(sector: int) -> tuple[int, int, int]:
    frames = sector + LEAD_IN
    minutes, remainder = divmod(frames, 60 * FRAMES_PER_SECOND)
    seconds, frame = divmod(remainder, FRAMES_PER_SECOND)
    return minutes, seconds, frame


def cdplayer_key(starts: Sequence[int], lead_out: int) -> str:
    """The section name Windows gives a disc, from its table of contents.

    The media identity sums each track's start address packed as minute,
    second and frame bytes. A disc of one or two tracks also adds its first
    track's frame and its length in frames, so short discs stay distinct.
    The key is hexadecimal without leading zeros, as EAC writes it.
    """
    if not starts or len(starts) > MAX_TRACKS:
        raise ValueError("A disc key needs between 1 and 99 tracks")
    if any(start < 0 for start in starts) or lead_out <= starts[0]:
        raise ValueError("The table of contents is not in order")

    serial = 0
    for start in starts:
        minutes, seconds, frame = _msf(start)
        serial += minutes << 16 | seconds << 8 | frame
    if len(starts) < 3:
        serial += _msf(starts[0])[2] + lead_out - starts[0]

    return f"{serial & 0xFFFFFFFF:X}"


def decode_ini(data: bytes) -> tuple[str, IniEncoding]:
    """Read the file as Windows would: UTF-16 or UTF-8 by their marks, else ANSI."""
    if len(data) > MAX_FILE_BYTES:
        raise ValueError("CDPLAYER.INI is too large")
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16"), IniEncoding.UTF16
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8"), IniEncoding.UTF8
    try:
        return data.decode("utf-8"), IniEncoding.UTF8
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace"), IniEncoding.ANSI


def encode_ini(text: str, encoding: IniEncoding) -> bytes:
    """Keep the file's own encoding; UTF-16 keeps a byte-order mark."""
    text = text.replace("\r\n", "\n").replace("\n", "\r\n")
    if encoding == IniEncoding.UTF16:
        return text.encode("utf-16")
    if encoding == IniEncoding.ANSI:
        return text.encode("cp1252")
    return text.encode("utf-8")


def ini_encoding_for(text: str, current: IniEncoding | None) -> IniEncoding:
    """A new file is UTF-16 so any title fits; ANSI changes only when it must."""
    if current is None:
        return IniEncoding.UTF16
    if current == IniEncoding.ANSI:
        try:
            text.encode("cp1252")
        except UnicodeEncodeError:
            return IniEncoding.UTF16
    return current


def _section_name(line: str) -> str | None:
    stripped = line.strip()
    if stripped.startswith("[") and "]" in stripped:
        return stripped[1 : stripped.index("]")].strip()
    return None


def _key_value(line: str) -> tuple[str, str] | None:
    stripped = line.strip()
    if not stripped or stripped.startswith(";") or "=" not in stripped:
        return None
    key, _separator, value = stripped.partition("=")
    value = value.strip()
    # The profile functions drop one pair of matching quotes round a value.
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    return key.strip(), value


def _section(lines: Sequence[str], key: str) -> dict[str, str] | None:
    """The first section with this name; names and keys ignore case."""
    values: dict[str, str] | None = None
    for line in lines:
        name = _section_name(line)
        if name is not None:
            if values is not None:
                break
            if name.casefold() == key.casefold():
                values = {}
            continue
        pair = _key_value(line) if values is not None else None
        if values is not None and pair is not None:
            values.setdefault(pair[0].casefold(), pair[1])
    return values


def read_entry(text: str, key: str) -> CdPlayerEntry | None:
    values = _section(text.splitlines(), key)
    if values is None:
        return None

    try:
        count = int(values.get("numtracks", "0"))
    except ValueError:
        count = 0
    count = max(0, min(MAX_TRACKS, count))
    tracks = tuple(values.get(str(index), "") for index in range(count))
    return CdPlayerEntry(
        artist=values.get("artist", ""),
        title=values.get("title", ""),
        tracks=tracks,
    )


def _entry_values(entry: CdPlayerEntry) -> list[tuple[str, str]]:
    tracks = entry.tracks[:MAX_TRACKS]
    values = [
        ("artist", entry.artist),
        ("title", entry.title),
        ("numtracks", str(len(tracks))),
    ]
    values.extend((str(index), title) for index, title in enumerate(tracks))
    # A line break would end the value early and start a stray key.
    return [(key, " ".join(value.splitlines())) for key, value in values]


def _write_entry(lines: list[str], key: str, entry: CdPlayerEntry) -> None:
    start = next(
        (
            index
            for index, line in enumerate(lines)
            if (name := _section_name(line)) is not None
            and name.casefold() == key.casefold()
        ),
        None,
    )
    if start is None:
        if lines and lines[-1].strip():
            lines.append("")
        lines.append(f"[{key}]")
        lines.extend(f"{name}={value}" for name, value in _entry_values(entry))
        return

    end = start + 1
    while end < len(lines) and _section_name(lines[end]) is None:
        end += 1
    # Like the Windows profile functions, replace each key where it stands and
    # add missing keys at the section's end; keys not written stay.
    insert_at = end
    while insert_at > start + 1 and not lines[insert_at - 1].strip():
        insert_at -= 1
    for name, value in _entry_values(entry):
        found = next(
            (
                index
                for index in range(start + 1, end)
                if (pair := _key_value(lines[index])) is not None
                and pair[0].casefold() == name.casefold()
            ),
            None,
        )
        if found is not None:
            lines[found] = f"{name}={value}"
        else:
            lines.insert(insert_at, f"{name}={value}")
            insert_at += 1
            end += 1


def write_entries(text: str, entries: Iterable[tuple[str, CdPlayerEntry]]) -> str:
    """The file's text with each entry written to its disc's section."""
    lines = text.splitlines()
    for key, entry in entries:
        _write_entry(lines, key, entry)
    return "\n".join(lines) + "\n"
