"""Recorder capabilities and job results are separate from read sessions."""

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Protocol, runtime_checkable

from openaudiocopy.core.control import CancellationToken

from .disc_types import DiscType
from .model import SessionStart, WritePlan, later_session


class WriteStage(StrEnum):
    PREPARING = "Preparing audio"
    CHECKING = "Checking recorder"
    WRITING = "Writing"
    FINALIZING = "Finishing disc"
    CANCELLING = "Cancelling"
    VERIFYING = "Verifying"
    ERASING = "Erasing"
    TESTING_CAPACITY = "Testing capacity"


@dataclass(frozen=True, slots=True)
class WriteProgress:
    stage: WriteStage
    completed: int = 0
    total: int = 0
    track: int | None = None
    # How full the recorder's buffer is, in percent, when the recorder says.
    buffer: int | None = None


Progress = Callable[[WriteProgress], None]


@dataclass(frozen=True, slots=True)
class Recorder:
    identifier: str
    name: str


class WriteCompletionAction(StrEnum):
    LEAVE = "leave"
    EJECT = "eject"
    RELOAD = "reload"


@dataclass(frozen=True, slots=True)
class RecorderCorrections:
    """A recorder's own Drive Options values, applied when its disc is checked."""

    write: int = 0
    read: int = 0
    completion: WriteCompletionAction = WriteCompletionAction.LEAVE
    # EAC's "Drive is able to write CD-Text" and "... UPC/ISRC": what the
    # write options start with for this recorder.
    cd_text: bool = False
    codes: bool = False
    # Overread into lead-in and lead-out when reading the written disc back.
    overread: bool = False


@dataclass(frozen=True, slots=True)
class WriteCapabilities:
    """What the recorder reports. None means it gave no answer for that feature.

    An undetermined feature may be attempted; test writing and audio before
    sector zero are used only when the recorder positively reports them.
    """

    cd_text: bool | None
    codes: bool | None
    indices: bool | None
    recorded_pregaps: bool | None
    negative_prefix: bool | None
    simulation: bool | None
    # A simulated write past the nominal capacity, to measure overburn.
    capacity_test: bool | None
    # Writing past the nominal capacity when asked to.
    overburn: bool | None = None
    # Writing a track under four seconds as it is, without padding it.
    short_tracks: bool | None = None
    # EAC's Close mode "Leave CD open": a session the next one can follow.
    leave_open: bool | None = None
    # Writing a new session after an open one.
    append_session: bool | None = None
    # A first track number other than 1.
    first_track_number: bool | None = None


class DiscStatus(StrEnum):
    """The disc status of MMC READ DISC INFORMATION, in EAC's words."""

    EMPTY = "Empty"
    OPEN_SESSION = "Open Session"
    FINISHED = "Finished"


@dataclass(frozen=True, slots=True)
class MediaDetails:
    """What the recorder reports about the disc beyond what writing needs.

    None and empty text mean the recorder gave no answer.
    """

    status: DiscStatus | None = None
    # Sectors already recorded.
    used: int | None = None
    # The disc type field, such as "CD-DA or CD-ROM" or "CD-ROM XA".
    disc_type: str = ""
    # The ATIP lead-in start as MM:SS:FF. It identifies the disc's
    # manufacturer; EAC shows it as the media identifier.
    atip_lead_in: str = ""
    manufacturer: str = ""
    # For a disc with an open session: the sessions it has, its last track
    # number and where the next session's lead-in starts.
    sessions: int = 0
    last_track: int = 0
    next_lead_in: int | None = None


@dataclass(frozen=True, slots=True)
class WritableMedia:
    recorder: Recorder
    generation: str
    kind: str
    blank: bool
    erasable: bool
    # The disc's nominal capacity in sectors, recorded or not.
    capacity: int
    speeds: tuple[int, ...]
    capabilities: WriteCapabilities
    details: MediaDetails = MediaDetails()

    @property
    def appendable(self) -> bool:
        """A disc left open, with room the recorder reports for a session."""
        return (
            not self.blank
            and self.details.status == DiscStatus.OPEN_SESSION
            and self.details.next_lead_in is not None
            and self.details.sessions > 0
        )

    def next_session(self, first_track: int | None = None) -> SessionStart:
        """Where the next session goes; its tracks continue the disc's numbering
        unless another first track number is chosen."""
        if self.blank:
            return SessionStart(first_track=first_track or 1)
        if not self.appendable:
            raise ValueError("Choose a blank disc or one left open")
        details = self.details
        assert details.next_lead_in is not None
        return later_session(
            details.next_lead_in,
            number=details.sessions + 1,
            first_track=first_track or details.last_track + 1,
        )

    @property
    def free(self) -> int | None:
        """Sectors still available for writing, when the recorder says."""
        if self.details.status == DiscStatus.FINISHED:
            return 0
        if self.blank:
            return self.capacity
        if self.details.used is None or not self.capacity:
            return None
        return max(0, self.capacity - self.details.used)


# EAC's Test CD-R Capacity simulates a 95-minute write; a disc's real capacity
# lies between its nominal size and that.
CAPACITY_TEST_SECTORS = 95 * 60 * 75


# As EAC does, the stated overburn capacity keeps one minute in hand below the
# furthest point the simulated write reached.
OVERBURN_MARGIN = 4500


@dataclass(frozen=True, slots=True)
class CapacityTest:
    """A simulated write past a disc's nominal capacity, as EAC's Test CD-R
    Capacity does. Nothing is recorded."""

    nominal: int
    # Sectors the simulated write asked for, and the furthest it reached.
    tested: int
    reached: int
    # The whole simulated write was accepted.
    completed: bool

    @property
    def overburn(self) -> int | None:
        """The capacity to rely on: the furthest point reached, less one minute."""
        if self.reached <= OVERBURN_MARGIN:
            return None
        return self.reached - OVERBURN_MARGIN

    @property
    def can_save(self) -> bool:
        """As in EAC, a result is saved only when it is not below nominal."""
        return self.overburn is not None and self.overburn >= self.nominal


@dataclass(frozen=True, slots=True)
class WriteOptions:
    speed_kbps: int = 0
    simulate: bool = False
    verify: bool = True
    write_offset: int = 0
    cd_text: bool = True
    codes: bool = True
    uppercase: bool = False
    include_artist: bool = False
    overread: bool = False
    completion: WriteCompletionAction = WriteCompletionAction.LEAVE
    # Answers to EAC's questions: write tracks under four seconds, and write
    # past the disc's nominal capacity.
    short_tracks: bool = False
    overburn: bool = False
    # EAC's Close mode and "First track number to be written". None continues
    # the disc's numbering: 1 on a blank disc.
    leave_open: bool = False
    first_track: int | None = None

    def __post_init__(self) -> None:
        try:
            object.__setattr__(
                self, "completion", WriteCompletionAction(self.completion)
            )
        except (TypeError, ValueError) as error:
            raise ValueError("Invalid action after writing") from error
        if type(self.speed_kbps) is not int or self.speed_kbps < 0:
            raise ValueError("Invalid writing speed")
        if type(self.write_offset) is not int or abs(self.write_offset) > 999999:
            raise ValueError("Invalid writing sample offset")
        if any(
            type(value) is not bool
            for value in (
                self.simulate,
                self.verify,
                self.cd_text,
                self.codes,
                self.uppercase,
                self.include_artist,
                self.overread,
                self.short_tracks,
                self.overburn,
                self.leave_open,
            )
        ):
            raise ValueError("Invalid writing option")
        if self.first_track is not None and (
            type(self.first_track) is not int or not 1 <= self.first_track <= 99
        ):
            raise ValueError("Invalid first track number")


@dataclass(frozen=True, slots=True)
class DroppedEdgeFrames:
    """Sample frames a write correction shifts off the ends of the written disc.

    A negative correction moves the audio earlier, so its first frames have no
    writable position before sector zero. A positive correction moves it later,
    so its last frames would lie in the lead-out. Both are dropped, as EAC does.
    """

    leading: int = 0
    leading_silent: bool = True
    trailing: int = 0
    trailing_silent: bool = True

    def __post_init__(self) -> None:
        if any(type(n) is not int or n < 0 for n in (self.leading, self.trailing)):
            raise ValueError("Invalid dropped sample count")
        if any(
            type(value) is not bool
            for value in (self.leading_silent, self.trailing_silent)
        ):
            raise ValueError("Invalid dropped sample content")

    @property
    def audio_lost(self) -> bool:
        return bool(
            (self.leading and not self.leading_silent)
            or (self.trailing and not self.trailing_silent)
        )

    def messages(self) -> tuple[str, ...]:
        """One sentence per affected end, for the write window and the report."""
        lines = []
        for position, count, silent in (
            ("first", self.leading, self.leading_silent),
            ("last", self.trailing, self.trailing_silent),
        ):
            if not count:
                continue

            content = "digital silence" if silent else "audio"
            lines.append(
                f"The write correction drops the {position} {count} samples of "
                f"the disc; they contain {content}."
            )
        return tuple(lines)


@dataclass(frozen=True, slots=True)
class PreparedDisc:
    plan: WritePlan
    pcm: Path
    sha256: str
    # Fingerprint of the exact image handed to the writer. Read-back uses the
    # unshifted planned audio; a drive's write offset is not its read correction.
    written_pcm: Path
    written_sha256: str
    write_offset: int = 0
    dropped: DroppedEdgeFrames = DroppedEdgeFrames()


@dataclass(frozen=True, slots=True)
class WriteCompletion:
    # Captured after finalization while the native backend still owns the drive.
    generation: str | None
    warnings: tuple[str, ...] = ()
    # The backend's own messages, including refused commands and sense data.
    diagnostics: tuple[str, ...] = ()


class RecorderFailure(ValueError):
    """A recorder operation failed; diagnostics are the backend's own messages."""

    def __init__(self, message: str, diagnostics: tuple[str, ...] = ()) -> None:
        super().__init__(message)
        self.diagnostics = diagnostics


@runtime_checkable
class MediaGenerationDrive(Protocol):
    @property
    def insertion_generation(self) -> str: ...


class WriterBackend(Protocol):
    def discover(self, cancel: CancellationToken) -> tuple[Recorder, ...]: ...

    def inspect(
        self, recorder: Recorder, cancel: CancellationToken
    ) -> WritableMedia: ...

    def write(
        self,
        media: WritableMedia,
        disc: PreparedDisc,
        options: WriteOptions,
        cancel: CancellationToken,
        progress: Progress,
    ) -> WriteCompletion: ...

    def erase(
        self,
        media: WritableMedia,
        cancel: CancellationToken,
        progress: Progress,
        *,
        quick: bool,
    ) -> None:
        """Blank a CD-RW: quickly (the table of contents only, as EAC's Quick
        Erase does) or completely."""
        ...

    def test_capacity(
        self,
        media: WritableMedia,
        sectors: int,
        speed_kbps: int,
        cancel: CancellationToken,
        progress: Progress,
    ) -> CapacityTest:
        """Simulate writing `sectors` of silence to find the real capacity."""
        ...


CANNOT_OVERBURN = (
    "This recorder cannot write past the disc's capacity with OpenAudioCopy"
)
CANNOT_WRITE_SHORT = (
    "This recorder cannot write tracks shorter than 4 seconds with OpenAudioCopy"
)
CANNOT_APPEND = (
    "This recorder cannot add a session to a disc left open with OpenAudioCopy"
)
CANNOT_LEAVE_OPEN = "This recorder cannot leave the CD open with OpenAudioCopy"
CANNOT_NUMBER = (
    "This recorder cannot start the track numbers elsewhere with OpenAudioCopy"
)


def check_media(media: WritableMedia, plan: WritePlan, options: WriteOptions) -> None:
    if media.kind not in ("CD-R", "CD-RW") or not (media.blank or media.appendable):
        raise ValueError("Choose a blank CD-R or CD-RW, or one left open")
    caps = media.capabilities
    if plan.session != media.next_session(options.first_track):
        raise ValueError("The disc changed; its next session is elsewhere")
    if not plan.session.first and not caps.append_session:
        raise ValueError(CANNOT_APPEND)
    if options.leave_open and not caps.leave_open:
        raise ValueError(CANNOT_LEAVE_OPEN)
    if plan.session.first_track != media.next_session().first_track and (
        not caps.first_track_number
    ):
        raise ValueError(CANNOT_NUMBER)
    if plan.short_tracks and not options.short_tracks:
        raise ValueError(
            "At least one track is shorter than 4 seconds, which is illegal for "
            "audio CDs"
        )
    if plan.short_tracks and caps.short_tracks is False:
        raise ValueError(CANNOT_WRITE_SHORT)
    if media.capacity < plan.lead_out:
        if not options.overburn:
            raise ValueError("The project exceeds this disc's capacity")
        if not caps.overburn:
            raise ValueError(CANNOT_OVERBURN)
        # Past the nominal capacity there is no room for another session.
        if options.leave_open:
            raise ValueError("A CD written past its capacity cannot be left open")
    if options.simulate and not caps.simulation:
        raise ValueError("This recorder cannot simulate this write")
    if options.speed_kbps and options.speed_kbps not in media.speeds:
        raise ValueError("The selected writing speed is unavailable")
    if plan.project.prefix and not caps.negative_prefix:
        raise ValueError("This recorder cannot preserve audio before sector zero")
    if any(t.indices for t in plan.tracks) and caps.indices is False:
        raise ValueError("This recorder cannot write additional track indices")
    if (
        any(t.metadata.index_one for t in plan.tracks)
        and caps.recorded_pregaps is False
    ):
        raise ValueError("This recorder cannot preserve recorded pregap audio")
    if (
        (
            plan.project.title
            or plan.project.performer
            or plan.project.composer
            or any(
                t.metadata.title or t.metadata.performer or t.metadata.composer
                for t in plan.tracks
            )
        )
        and options.cd_text
        and caps.cd_text is False
    ):
        raise ValueError("This recorder cannot write the project's CD-Text")
    if (
        (plan.project.catalog or any(t.metadata.isrc for t in plan.tracks))
        and options.codes
        and caps.codes is False
    ):
        raise ValueError("This recorder cannot write the project's MCN or ISRC")


@dataclass(frozen=True, slots=True)
class WriteLimits:
    """Which of EAC's questions come before a write.

    A disc type tested with Test CD-R Capacity may be filled up to its
    measured overburn capacity without a question; past that, or past the
    nominal capacity of an untested disc, EAC asks first.
    """

    short_tracks: tuple[int, ...]
    past_nominal: bool
    # The tested type whose overburn capacity the project exceeds.
    past_tested: DiscType | None
    past_untested: bool


def write_limits(
    plan: WritePlan, media: WritableMedia, disc_type: DiscType | None
) -> WriteLimits:
    past_nominal = plan.lead_out > media.capacity
    past_tested = (
        disc_type
        if disc_type is not None and plan.lead_out > disc_type.overburn
        else None
    )
    return WriteLimits(
        short_tracks=plan.short_tracks,
        past_nominal=past_nominal,
        past_tested=past_tested,
        past_untested=past_nominal and disc_type is None,
    )
