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


# Four seconds: the shortest track the audio CD standard allows.
MIN_TRACK_SECTORS = 300
# The silent pregap before a session's first track.
SESSION_PREGAP = 150
# A later session's lead-in, and the lead-out after the first and later sessions.
LEAD_IN_SECTORS = 4500
FIRST_LEAD_OUT_SECTORS = 6750
LATER_LEAD_OUT_SECTORS = 2250


@dataclass(frozen=True, slots=True)
class SessionStart:
    """Where a session's tracks go on the disc.

    The first session's program area starts at sector -150, with the first
    track's two-second pregap before sector zero. A later session starts after
    the previous session's lead-out and its own lead-in.
    """

    # The first sector of the program area: the first track's pregap.
    program: int = -SESSION_PREGAP
    first_track: int = 1
    number: int = 1

    def __post_init__(self) -> None:
        _integer(self.first_track, "first track number", minimum=1, maximum=99)
        _integer(self.number, "session number", minimum=1, maximum=99)
        _integer(
            self.program, "session start", minimum=-SESSION_PREGAP, maximum=MAX_SECTORS
        )
        if (self.number == 1) != (self.program == -SESSION_PREGAP):
            raise ValueError("Only the first session starts at sector -150")

    @property
    def first(self) -> bool:
        return self.number == 1

    @property
    def lead_in(self) -> int:
        """Where a later session's lead-in starts; the drive knows the first's."""
        return self.program - LEAD_IN_SECTORS

    @property
    def lead_out_sectors(self) -> int:
        return FIRST_LEAD_OUT_SECTORS if self.first else LATER_LEAD_OUT_SECTORS


FIRST_SESSION = SessionStart()


def later_session(lead_in: int, number: int, first_track: int) -> SessionStart:
    """The session the drive reports room for after an open session."""
    return SessionStart(
        program=lead_in + LEAD_IN_SECTORS, first_track=first_track, number=number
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

    @property
    def short(self) -> bool:
        """Shorter than the four seconds from INDEX 01 the CD standard requires.

        EAC writes such a track when asked to ignore the limit.
        """
        return self.end - self.index_one < MIN_TRACK_SECTORS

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
    session: SessionStart = FIRST_SESSION

    @property
    def frames(self) -> int:
        """The session's audio, from its first track's pregap to the lead-out."""
        return (self.lead_out - self.session.program) * FRAMES_PER_SECTOR

    @property
    def last_track(self) -> int:
        return self.tracks[-1].number

    @property
    def short_tracks(self) -> tuple[int, ...]:
        return tuple(track.number for track in self.tracks if track.short)


def plan_disc(project: DiscProject, session: SessionStart = FIRST_SESSION) -> WritePlan:
    """Place a project's tracks on the disc, in the given session.

    The prepared audio is the same in every session; only its addresses move.
    """
    if project.prefix and not session.first:
        raise ValueError(
            "Audio before the first track can only be written in the first session"
        )
    if session.first_track + len(project.tracks) - 1 > 99:
        raise ValueError("An audio CD's track numbers end at 99")

    tracks = []
    cursor = session.program
    for position, track in enumerate(project.tracks):
        pieces = []
        leading = track.pregap * FRAMES_PER_SECTOR
        if position == 0:
            silence = AudioSlice(None, 0, SESSION_PREGAP * FRAMES_PER_SECTOR)
            pieces.extend(project.prefix or (silence,))
            leading += SESSION_PREGAP * FRAMES_PER_SECTOR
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
        if end > MAX_SECTORS:
            raise ValueError("The disc exceeds the supported CD address range")
        tracks.append(
            PlannedTrack(
                number=session.first_track + position,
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
    if cursor + session.lead_out_sectors > 100 * 60 * 75:
        raise ValueError("The session's lead-out exceeds the CD address range")
    return WritePlan(
        project=project, tracks=tuple(tracks), lead_out=cursor, session=session
    )
