"""Presentation data for the UI. These types do not read or process audio."""

from dataclasses import dataclass, field
from enum import StrEnum

from openaudiocopy.core.models.audio import GapPolicy
from openaudiocopy.core.models.tags import TagValues
from openaudiocopy.core.models.units import FRAMES_PER_SECTOR, SampleRange
from openaudiocopy.library.model import Artwork, DiscIdentifier


class GapHandling(StrEnum):
    LEAVE_OUT = "Leave out gaps"
    PREVIOUS = "Append gaps to previous track"
    NEXT = "Append gaps to next track"

    @property
    def policy(self) -> GapPolicy:
        return {
            GapHandling.LEAVE_OUT: GapPolicy.LEAVE_OUT,
            GapHandling.PREVIOUS: GapPolicy.PREVIOUS,
            GapHandling.NEXT: GapPolicy.NEXT,
        }[self]


@dataclass(slots=True)
class Track:
    number: int
    title: str
    artist: str = ""
    composer: str = ""
    start_frames: int = 0
    length_frames: int = 0
    gap_frames: int | None = None
    checked: bool = True
    copy_crc: str = ""
    test_crc: str = ""
    copy_status: str = ""
    peak: str = ""
    # The TOC's pre-emphasis flag; None when the disc did not say.
    pre_emphasis: bool | None = None
    extended: str = ""
    tags: TagValues = ()
    output_range: SampleRange | None = None

    @property
    def display_start_frames(self) -> int:
        if self.output_range is None:
            return self.start_frames
        return self.output_range.start // FRAMES_PER_SECTOR

    @property
    def display_length_frames(self) -> int:
        if self.output_range is None:
            return self.length_frames
        return self.output_range.frames // FRAMES_PER_SECTOR


@dataclass(slots=True)
class Disc:
    title: str = ""
    artist: str = ""
    performer: str = ""
    conductor: str = ""
    ensemble: str = ""
    publisher: str = ""
    year: str = ""
    genre: str = ""
    composer: str = ""
    comment: str = ""
    category: str = "misc"
    various_artists: bool = False
    upc: str = ""
    extended: str = ""
    tags: TagValues = ()
    first_track: int = 1
    disc_count: int | None = None
    disc_number: int | None = None
    tracks: list[Track] = field(default_factory=list)
    identifiers: tuple[DiscIdentifier, ...] = ()
    library_id: str | None = None
    artwork: tuple[Artwork, ...] = ()
    metadata_defaults: dict[str, str | int | bool] = field(default_factory=dict)


# What a loaded disc without information shows as its title and artist. They
# are OAC's text, not the user's information.
UNTITLED_DISC = "Audio disc"
UNTITLED_VIRTUAL_DISC = "Virtual audio disc"
VIRTUAL_DISC_ARTIST = "Generated stereo samples"
PLACEHOLDER_TEXTS = frozenset(
    (UNTITLED_DISC, UNTITLED_VIRTUAL_DISC, VIRTUAL_DISC_ARTIST),
)

# Tags read from the disc itself; clearing the CD information keeps them.
DISC_READ_TRACK_TAGS = frozenset({"ISRC"})


def clear_disc_information(disc: Disc, base_name: str) -> None:
    """Delete the CD information, as EAC's Clear Actual CD Information does.

    Every title becomes the base name and track number. What was read from
    the disc stays: its layout, CRCs, gaps, UPC, ISRCs and first track number.
    Provider links and cover art go, since they described the cleared release.
    """
    base_name = base_name.strip()
    if not base_name:
        raise ValueError("Enter a base name for the track titles")

    for name in (
        "title",
        "artist",
        "performer",
        "conductor",
        "ensemble",
        "publisher",
        "year",
        "genre",
        "composer",
        "comment",
        "extended",
    ):
        setattr(disc, name, "")
    disc.category = "misc"
    disc.various_artists = False
    disc.tags = ()
    disc.disc_count = None
    disc.disc_number = None
    disc.identifiers = ()
    disc.artwork = ()
    # As for a disc without information: these are defaults, not supplied values.
    disc.metadata_defaults.update({"category": "misc", "various_artists": False})

    for track in disc.tracks:
        track.title = f"{base_name} {track.number:02d}"
        track.artist = ""
        track.composer = ""
        track.extended = ""
        track.tags = tuple(
            (name, value) for name, value in track.tags if name in DISC_READ_TRACK_TAGS
        )


# What Clear Actual CD Information changes, and Undo brings back.
CLEARED_DISC_FIELDS = (
    "title",
    "artist",
    "performer",
    "conductor",
    "ensemble",
    "publisher",
    "year",
    "genre",
    "composer",
    "comment",
    "extended",
    "category",
    "various_artists",
    "tags",
    "disc_count",
    "disc_number",
    "identifiers",
    "artwork",
    "metadata_defaults",
)
CLEARED_TRACK_FIELDS = ("title", "artist", "composer", "extended", "tags")


def restore_disc_information(disc: Disc, saved: Disc) -> None:
    """Undo clear_disc_information with a copy of the disc taken before it.

    Only the CD information comes back; what was read since, such as CRCs,
    stays.
    """
    for name in CLEARED_DISC_FIELDS:
        setattr(disc, name, getattr(saved, name))
    before = {track.number: track for track in saved.tracks}
    for track in disc.tracks:
        old = before.get(track.number)
        if old is None:
            continue
        for name in CLEARED_TRACK_FIELDS:
            setattr(track, name, getattr(old, name))


def format_frames(frames: int) -> str:
    """Display a CD position in minutes, seconds and 75 Hz frames."""
    seconds, frame = divmod(frames, 75)
    minutes, second = divmod(seconds, 60)
    return f"{minutes:02}:{second:02}.{frame:02}"


def demo_disc() -> Disc:
    """Return a fresh, deterministic UI fixture; no real CD or metadata lookup."""
    titles = (
        ("First Light", 232),
        ("Open Water", 284),
        ("The Long Way Home", 317),
        ("Small Hours", 198),
        ("Between Stations", 261),
        ("Northern Lights", 342),
        ("After the Rain", 225),
        ("Still Life", 290),
        ("Last Train", 253),
        ("A Quiet Place", 306),
        ("Daybreak", 278),
        ("Home Again", 241),
    )

    tracks: list[Track] = []
    position = 0

    for number, (title, seconds) in enumerate(titles, 1):
        tracks.append(
            Track(
                number,
                title,
                "The Example Ensemble",
                "A. Example",
                position,
                seconds * 75,
                150 if number == 1 else None,
            )
        )
        position += seconds * 75

    return Disc(
        title="Open Horizons",
        artist="The Example Ensemble",
        performer="",
        year="2026",
        genre="Jazz",
        composer="A. Example",
        comment="Demonstration data",
        disc_number=1,
        disc_count=1,
        tracks=tracks,
    )
