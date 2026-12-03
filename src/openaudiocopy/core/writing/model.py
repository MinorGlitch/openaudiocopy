"""An authored disc keeps audio slices and track boundaries explicit."""

from dataclasses import dataclass

from openaudiocopy.core.models.units import FRAMES_PER_SECTOR

from .codes import normalize_catalog, normalize_isrc

MAX_SECTORS = 99 * 60 * 75


def _integer(value: int, name: str, *, maximum: int, minimum: int = 0) -> None:
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"Invalid {name}")


def _text(value: str) -> None:
    if (
        not isinstance(value, str)
        or len(value) > 4096
        or any(ord(char) < 32 or char == "\x7f" for char in value)
    ):
        raise ValueError("Disc text contains unsupported characters or is too long")


@dataclass(frozen=True, slots=True)
class AudioSlice:
    source: str | None
    start: int
    frames: int

    def __post_init__(self) -> None:
        _integer(self.start, "source position", maximum=MAX_SECTORS * 588)
        _integer(self.frames, "audio length", minimum=1, maximum=MAX_SECTORS * 588)
        if self.source is None:
            if self.start:
                raise ValueError("Silence does not have a source position")
        elif not isinstance(self.source, str) or not self.source:
            raise ValueError("An audio slice needs a source")


@dataclass(frozen=True, slots=True)
class DiscTrack:
    audio: tuple[AudioSlice, ...]
    # INDEX 01 and subsequent index positions are relative to this track's
    # stored audio, before generated silence is inserted.
    index_one: int = 0
    indices: tuple[int, ...] = ()
    pregap: int = 0
    postgap: int = 0
    title: str = ""
    performer: str = ""
    composer: str = ""
    isrc: str = ""
    pre_emphasis: bool = False
    copy_permitted: bool = False

    def __post_init__(self) -> None:
        if not self.audio or len(self.audio) > 4096:
            raise ValueError("A track needs a bounded list of audio slices")
        for value in (self.pregap, self.postgap):
            _integer(value, "gap length", maximum=MAX_SECTORS)
        _integer(self.index_one, "INDEX 01", maximum=self.frames - 1)
        previous = self.index_one
        if previous % FRAMES_PER_SECTOR or len(self.indices) > 98:
            raise ValueError("Track indices must be sector aligned")
        for position in self.indices:
            _integer(position, "index position", maximum=self.frames - 1)
            if position <= previous or position % FRAMES_PER_SECTOR:
                raise ValueError("Track indices must increase in whole sectors")
            previous = position
        for value in (self.title, self.performer, self.composer, self.isrc):
            _text(value)
        # Imported codes remain editable. Their disc-format constraints apply
        # when code output is enabled, before preparation or recorder access.
        object.__setattr__(self, "isrc", normalize_isrc(self.isrc))
        if type(self.pre_emphasis) is not bool or type(self.copy_permitted) is not bool:
            raise ValueError("Track flags must be boolean")

    @property
    def frames(self) -> int:
        return sum(piece.frames for piece in self.audio)


@dataclass(frozen=True, slots=True)
class DiscProject:
    tracks: tuple[DiscTrack, ...]
    title: str = ""
    performer: str = ""
    composer: str = ""
    catalog: str = ""
    # The physical -150..-1 prefix is separate from a conventional HTOA pregap.
    # An empty tuple means silence. Backends must declare support for other PCM.
    prefix: tuple[AudioSlice, ...] = ()

    def __post_init__(self) -> None:
        if not 1 <= len(self.tracks) <= 99:
            raise ValueError("An audio CD needs between 1 and 99 tracks")
        for value in (self.title, self.performer, self.composer, self.catalog):
            _text(value)
        object.__setattr__(self, "catalog", normalize_catalog(self.catalog))
        if self.prefix and sum(p.frames for p in self.prefix) != 150 * 588:
            raise ValueError(
                "The physical disc prefix must contain exactly 150 sectors"
            )


@dataclass(frozen=True, slots=True)
class PlannedTrack:
    number: int
    start: int
    index_one: int
    end: int
    indices: tuple[int, ...]
    audio: tuple[AudioSlice, ...]
    padding_frames: int
    metadata: DiscTrack

    @property
    def pregap(self) -> int:
        return self.index_one - self.start

    def index_at(self, sector: int) -> int:
        """The index number in effect at a disc sector inside this track."""
        index = 0
        for number, start in ((1, self.index_one), *enumerate(self.indices, 2)):
            if sector >= start:
                index = number
        return index


@dataclass(frozen=True, slots=True)
class WritePlan:
    project: DiscProject
    tracks: tuple[PlannedTrack, ...]
    lead_out: int

    @property
    def frames(self) -> int:
        return (self.lead_out + 150) * FRAMES_PER_SECTOR


def plan_disc(project: DiscProject) -> WritePlan:
    tracks = []
    cursor = -150
    for number, track in enumerate(project.tracks, 1):
        pieces = []
        leading = track.pregap * FRAMES_PER_SECTOR
        if number == 1:
            pieces.extend(project.prefix or (AudioSlice(None, 0, 150 * 588),))
            leading += 150 * FRAMES_PER_SECTOR
        if track.pregap:
            pieces.append(AudioSlice(None, 0, track.pregap * 588))
        pieces.extend(track.audio)

        padding = (-track.frames) % FRAMES_PER_SECTOR
        if padding:
            pieces.append(AudioSlice(None, 0, padding))
        if track.postgap:
            pieces.append(AudioSlice(None, 0, track.postgap * 588))
        index_one = cursor + (leading + track.index_one) // 588
        end = cursor + sum(piece.frames for piece in pieces) // 588
        if end - index_one < 300:
            raise ValueError(f"Track {number:02d} must contain at least four seconds")
        if end > MAX_SECTORS:
            raise ValueError("The disc exceeds the supported CD address range")
        tracks.append(
            PlannedTrack(
                number=number,
                start=cursor,
                index_one=index_one,
                end=end,
                indices=tuple(cursor + (leading + p) // 588 for p in track.indices),
                audio=tuple(pieces),
                padding_frames=padding,
                metadata=track,
            ),
        )
        cursor = end
    return WritePlan(project=project, tracks=tuple(tracks), lead_out=cursor)
