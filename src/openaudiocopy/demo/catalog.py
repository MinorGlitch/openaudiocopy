"""Synthetic albums with real CD geometry; no copyrighted recordings or metadata."""

from dataclasses import dataclass
from enum import StrEnum

from openaudiocopy.core.models.disc import (
    DiscLayout,
    DiscSession,
    DiscTrack,
    TrackIndex,
    TrackKind,
)
from openaudiocopy.core.models.units import SectorAddress

TITLES = (
    "First Light",
    "Open Water",
    "The Long Way Home",
    "Small Hours",
    "Between Stations",
    "Northern Lights",
    "After the Rain",
    "Still Life",
    "Last Train",
    "A Quiet Place",
    "Daybreak",
    "Home Again",
)
ARTIST = "The Example Ensemble"


class Scenario(StrEnum):
    CLEAN = "Clean disc"
    RECOVERABLE = "Recoverable read errors"
    DAMAGED = "Persistent damage · CTDB repair"
    UNREADABLE = "Unreadable sector"
    MEDIA_CHANGE = "Disc removed during reading"
    CACHED = "Drive with an audio cache"
    GAP_AUDIO = "Hidden audio before track 01"
    GAP_RECOVERABLE = "Recoverable gap read errors"
    GAP_UNREADABLE = "Unreadable gap"
    ABSENT = "Disc absent from verification databases"
    UNAVAILABLE = "Verification services unavailable"
    NO_DISC_METADATA = "No CD-Text or disc identifiers"
    INVALID_CD_TEXT = "Damaged CD-Text"
    MULTILINGUAL_CD_TEXT = "CD-Text in English and French"
    CONFLICTING_CODES = "Conflicting disc identifiers"
    METADATA_UNSUPPORTED = "Drive cannot read disc metadata"
    METADATA_READ_ERROR = "Disc metadata read errors"


@dataclass(frozen=True)
class Album:
    key: str
    title: str
    seconds: tuple[int, ...]
    mixed: bool = False

    @property
    def layout(self) -> DiscLayout:
        # Four seconds before INDEX 01 lets image/gap workflows exercise HTOA.
        position = 300
        tracks = []
        for number, seconds in enumerate(self.seconds, 1):
            gap = 300 if number == 1 else (150 if number % 3 else 0)
            indices = []
            if gap:
                indices.append(TrackIndex(0, SectorAddress(position - gap)))
            indices.append(TrackIndex(1, SectorAddress(position)))
            if number == 3:
                indices.append(TrackIndex(2, SectorAddress(position + 225)))
            end = position + seconds * 75
            tracks.append(
                DiscTrack(
                    number=number,
                    start=SectorAddress(position),
                    end=SectorAddress(end),
                    indices=tuple(indices),
                    copy_permitted=True,
                )
            )
            position = end

        sessions = [DiscSession(1, 1, len(tracks), SectorAddress(position))]
        if self.mixed:
            number = len(tracks) + 1
            start = position + 11400
            position = start + 1500
            tracks.append(
                DiscTrack(
                    number=number,
                    start=SectorAddress(start),
                    end=SectorAddress(position),
                    kind=TrackKind.DATA,
                    indices=(TrackIndex(1, SectorAddress(start)),),
                )
            )
            sessions.append(DiscSession(2, number, number, SectorAddress(position)))
        return DiscLayout(
            media_id=f"demo:{self.key}",
            tracks=tuple(tracks),
            lead_out=SectorAddress(position),
            sessions=tuple(sessions),
        )

    @property
    def label(self) -> str:
        seconds = sum(self.seconds)
        return (
            f"{self.title} — {len(self.seconds)} tracks, "
            f"{seconds // 60}:{seconds % 60:02d}"
        )


ALBUMS = (
    Album(
        "horizons",
        "Open Horizons",
        (232, 284, 317, 198, 261, 342, 225, 290, 253, 306, 278, 241),
    ),
    Album("quick", "Open Horizons · short test disc", (12, 14, 16, 13, 15, 17)),
    Album("night", "Night Sessions · short test disc", (13, 15, 17, 14, 16, 18)),
    Album("extra", "Open Horizons · CD Extra", (12, 14, 16, 13, 15, 17), True),
)


def album_by_key(key: str) -> Album:
    for album in ALBUMS:
        if album.key == key:
            return album
    raise ValueError(f"Unknown virtual album: {key}")
