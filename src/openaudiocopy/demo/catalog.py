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
    LIBRARY = "Library with incomplete metadata and alternate releases"
    OTHER_PRESSING = "AccurateRip matches other pressing offsets"
    PRE_EMPHASIS = "Pre-emphasis on alternate tracks"
    EMPHASIS_CONFLICT = "Conflicting pre-emphasis indications"
    EMPHASIS_UNAVAILABLE = "Pre-emphasis · subchannel unavailable"
    CLEAN = "Clean disc"
    RECOVERABLE = "Recoverable read errors"
    DENSE_ERRORS = "Scattered recoverable sample damage"
    REPEATED_ERRORS = "Matching errors in the first two reads"
    CORRELATED_ERRORS = "Repeated wrong values outvote correct reads"
    CORRELATED_REPAIR = "Repeated errors repaired using disputed positions"
    DENSE_CONFLICTS = "Repeated errors between short matching fragments"
    CORRELATED_ORDERING = "Repeated sample-order errors"
    WRONG_ANCHOR = "Wrong overlap challenged by later reads"
    BIT_RECOVERY = "Distributed bit errors requiring database verification"
    MIXED_CONFLICTS_REPAIR = "Precise repair hints with broad ordering uncertainty"
    DAMAGED = "Persistent damage · CTDB repair"
    RETRY_REQUIRED = "Damage requiring extended recovery"
    REVISIT = "Damage recovered on a later pass"
    DATABASE_CONFIRM = "Unresolved reads · AccurateRip recovery"
    DATABASE_REPAIR = "Unresolved reads · CTDB recovery"
    UNREADABLE = "Unreadable sector"
    MEDIA_CHANGE = "Disc removed during reading"
    CACHED = "Drive with an audio cache"
    SLOW_C2 = "Drive with slower C2 reads"
    SLOW_REGION = "Cached drive with a slow readable region"
    GAP_AUDIO = "Hidden audio before track 01"
    HTOA_NEGATIVE = "Extended first-track hidden audio"
    HTOA_PARTIAL = "Partially discoverable hidden audio"
    HTOA_UNREADABLE = "Hidden audio with an unreadable beginning"
    GAP_RECOVERABLE = "Recoverable gap read errors"
    GAP_UNREADABLE = "Unreadable gap"
    GAP_Q_ERRORS = "Damaged and stale gap positions"
    ABSENT = "Disc absent from verification databases"
    UNAVAILABLE = "Verification services unavailable"
    NO_DISC_METADATA = "No CD-Text or disc identifiers"
    INVALID_CD_TEXT = "Damaged CD-Text"
    MULTILINGUAL_CD_TEXT = "CD-Text in English and French"
    CONFLICTING_CODES = "Conflicting disc identifiers"
    METADATA_UNSUPPORTED = "Drive cannot read disc metadata"
    METADATA_READ_ERROR = "Disc metadata read errors"
    SPEED_RECOVERY = "Read errors that improve at lower speed"
    SPEED_RECURRING = "Recurring read errors at higher speeds"
    SPEED_ROUNDED = "Drive rounds speed requests"
    SPEED_IGNORED = "Drive ignores speed requests"
    SPEED_UNSUPPORTED = "Drive speed control unavailable"
    TRAY_BUSY = "Tray command refused · drive in use"
    TRAY_UNSUPPORTED = "Tray control unavailable"
    LEAD_IN = "Lead-in recovery · −47 sample correction"
    LEAD_OUT = "Lead-out recovery · +47 sample correction"
    LEAD_IN_UNREADABLE = "Unavailable lead-in · −47 sample correction"
    LEAD_OUT_UNREADABLE = "Unavailable lead-out · +47 sample correction"

    @property
    def read_correction(self) -> int:
        if self in (Scenario.LEAD_IN, Scenario.LEAD_IN_UNREADABLE):
            return -47
        if self in (Scenario.LEAD_OUT, Scenario.LEAD_OUT_UNREADABLE):
            return 47
        return 0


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
