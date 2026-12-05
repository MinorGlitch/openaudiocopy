"""Read and write disc information in Windows CD Player's CDPLAYER.INI.

EAC uses the file in the Windows folder. OAC does the same on Windows and keeps
the file in its settings folder elsewhere; the virtual workspace has its own.
"""

import os
import sys
import tempfile
from collections.abc import Iterable
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.disc_metadata.cdplayer_ini import (
    MAX_FILE_BYTES,
    CdPlayerEntry,
    cdplayer_key,
    decode_ini,
    encode_ini,
    ini_encoding_for,
    read_entry,
    write_entries,
)
from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.library.model import DiscRecord
from openaudiocopy.library.repository import Library

FILE_NAME = "cdplayer.ini"
# Saved discs carry the key EAC stored for them under this scheme.
KEY_SCHEME = "cdplayer_ini"


def cdplayer_ini_location(
    settings_folder: Path, *, platform: str = sys.platform
) -> Path:
    """Windows keeps CDPLAYER.INI in its own folder, as Windows CD Player did."""
    if platform == "win32":
        windows = os.environ.get("WINDIR") or os.environ.get("SYSTEMROOT")
        if windows:
            return Path(windows) / FILE_NAME
    return settings_folder / FILE_NAME


def layout_key(layout: DiscLayout) -> str:
    """The loaded disc's key, from its whole table of contents."""
    return cdplayer_key([int(track.start) for track in layout.tracks], layout.lead_out)


def record_key(record: DiscRecord) -> str | None:
    """A saved disc's key: the one EAC stored, else one from its saved tracks.

    Saved discs keep only their audio tracks, so a disc with a data track needs
    the stored key to match the one Windows gives it.
    """
    for identifier in record.identifiers:
        if identifier.scheme == KEY_SCHEME:
            value = int(identifier.value, 16)
            return f"{value:X}" if value else None

    starts = [track.start for track in record.tracks]
    if not starts or record.lead_out is None or None in starts:
        return None
    try:
        return cdplayer_key(
            [int(start) for start in starts if start is not None], int(record.lead_out)
        )
    except ValueError:
        return None


def record_entry(
    record: DiscRecord, positions: Iterable[int] | None = None
) -> CdPlayerEntry:
    """The disc's titles by table-of-contents position.

    positions lists every track number on the disc in order, so a data track
    keeps its key; without it the saved tracks are the whole disc.
    """
    numbers = (
        list(positions) if positions is not None else [t.number for t in record.tracks]
    )
    titles = {track.number: track.title or "" for track in record.tracks}
    return CdPlayerEntry(
        artist=record.metadata.artist or "",
        title=record.metadata.title or "",
        tracks=tuple(titles.get(number, "") for number in numbers),
    )


def _read(path: Path) -> bytes | None:
    try:
        with path.open("rb") as stream:
            data = stream.read(MAX_FILE_BYTES + 1)
    except FileNotFoundError:
        return None
    if len(data) > MAX_FILE_BYTES:
        raise ValueError("CDPLAYER.INI is too large")
    return data


def find_entry(path: Path, key: str) -> CdPlayerEntry | None:
    data = _read(path)
    if data is None:
        return None
    return read_entry(decode_ini(data)[0], key)


def write_cdplayer_ini(
    path: Path,
    entries: Iterable[tuple[str, CdPlayerEntry]],
    cancel: CancellationToken,
) -> int:
    """Write each entry into the file, keeping everything else. Returns the count."""
    data = _read(path)
    text, encoding = ("", None) if data is None else decode_ini(data)

    written = list(entries)
    cancel.check()
    text = write_entries(text, written)
    encoded = encode_ini(text, ini_encoding_for(text, encoding))

    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(dir=path.parent, prefix=".oac-cdplayer-")
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        cancel.check()
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return len(written)


def library_entries(
    library: Library, cancel: CancellationToken
) -> list[tuple[str, CdPlayerEntry]]:
    """Every saved disc with a key, ordered by artist and title as EAC reads them."""
    entries = []
    with library._connection() as db:
        db.execute("BEGIN")
        identifiers = [
            row["id"]
            for row in db.execute("SELECT id FROM discs ORDER BY artist,title,id")
        ]
        for identifier in identifiers:
            cancel.check()
            record = Library._get(db, identifier)
            key = record_key(record)
            if key is not None:
                entries.append((key, record_entry(record)))
    return entries
