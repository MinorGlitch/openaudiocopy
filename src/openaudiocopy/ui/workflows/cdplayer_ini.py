"""Database → Get CD Information From → CDPLAYER.INI."""

from typing import TYPE_CHECKING

from openaudiocopy.application.cdplayer_ini import find_entry, layout_key

if TYPE_CHECKING:
    from openaudiocopy.ui.controller import WindowController

TITLE = "CDPLAYER.INI"
# The track list's title and artist limit, as for clipboard import.
MAX_TEXT = 127


def import_cdplayer_ini(controller: WindowController) -> None:
    """Take the disc's artist, title and track titles from its CDPLAYER.INI entry.

    The file has no track artists, so every listed track takes the disc artist,
    as in EAC, which fills a cleared record from the entry.
    """
    if controller.window.closing or controller.workspaces.busy:
        return
    drive = controller.audio_drive
    if drive is None:
        controller._message(TITLE, "Load an audio source first.")
        return

    path = controller.persistence.cdplayer_ini_location()
    try:
        entry = find_entry(path, layout_key(drive.layout))
    except (OSError, ValueError) as error:
        controller._message(TITLE, f"{path} could not be read: {error}")
        return
    if entry is None:
        controller._message(TITLE, f"This CD has no entry in {path}.")
        return

    disc = controller.disc
    disc.artist = entry.artist[:MAX_TEXT]
    disc.title = entry.title[:MAX_TEXT]
    disc.various_artists = False
    positions = {track.number: index for index, track in enumerate(drive.layout.tracks)}
    for track in disc.tracks:
        index = positions.get(track.number)
        if index is None or index >= len(entry.tracks):
            continue
        track.title = entry.tracks[index][:MAX_TEXT]
        track.artist = disc.artist

    controller.window.metadata.set_disc(disc)
    controller.window.model.refresh()
