"""Serialize resolved local audio files as portable M3U playlists."""

import locale
import os
from pathlib import Path

from openaudiocopy.core.models.playlist import PlaylistEntry, PlaylistSettings
from openaudiocopy.core.models.units import SAMPLE_RATE


def playlist_encoding(settings: PlaylistSettings) -> str:
    """Freeze the selected encoding when planning, including for later restarts."""
    return "utf-8" if settings.utf8 else locale.getencoding()


def render_playlist(
    entries: tuple[PlaylistEntry, ...],
    destination: Path,
    *,
    extended: bool,
    encoding: str,
) -> bytes:
    if not entries:
        raise ValueError("A playlist needs at least one completed audio file")
    lines = ["#EXTM3U"] if extended else []
    for entry in entries:
        # Absolute local paths and URLs are never emitted. Prefix every relative
        # path so a filename starting '#' cannot become an M3U directive.
        relative = Path(os.path.relpath(entry.path, destination.parent)).as_posix()
        if any(character in relative for character in ("\r", "\n", "\x00")):
            raise ValueError("Playlist filenames cannot contain line breaks or NUL")
        if extended:
            title = " ".join(
                "".join(c if c.isprintable() else " " for c in entry.title).split()
            )
            seconds = entry.frames // SAMPLE_RATE
            lines.append(f"#EXTINF:{seconds},{title}")
        lines.append("./" + relative)
    try:
        return ("\n".join(lines) + "\n").encode(encoding)
    except UnicodeEncodeError as error:
        raise ValueError(
            "Playlist text cannot be represented in the selected text encoding; "
            "enable UTF-8 playlists"
        ) from error
