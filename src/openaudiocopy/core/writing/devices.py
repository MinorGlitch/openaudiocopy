"""Recorder capabilities and job results are separate from read sessions."""

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Protocol, runtime_checkable

from openaudiocopy.core.control import CancellationToken

from .model import WritePlan


class WriteStage(StrEnum):
    PREPARING = "Preparing audio"
    CHECKING = "Checking recorder"
    WRITING = "Writing"
    FINALIZING = "Finishing disc"
    CANCELLING = "Cancelling"
    VERIFYING = "Verifying"
    ERASING = "Erasing"


@dataclass(frozen=True, slots=True)
class WriteProgress:
    stage: WriteStage
    completed: int = 0
    total: int = 0
    track: int | None = None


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
    write: int = 0
    read: int = 0
    completion: WriteCompletionAction = WriteCompletionAction.LEAVE


@dataclass(frozen=True, slots=True)
class WriteCapabilities:
    cd_text: bool
    codes: bool
    indices: bool
    recorded_pregaps: bool
    negative_prefix: bool
    simulation: bool


@dataclass(frozen=True, slots=True)
class WritableMedia:
    recorder: Recorder
    generation: str
    kind: str
    blank: bool
    erasable: bool
    capacity: int
    speeds: tuple[int, ...]
    capabilities: WriteCapabilities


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
            )
        ):
            raise ValueError("Invalid writing option")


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


@dataclass(frozen=True, slots=True)
class WriteCompletion:
    # Captured after finalization while the native backend still owns the drive.
    generation: str | None
    warnings: tuple[str, ...] = ()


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
    ) -> None: ...


def check_media(media: WritableMedia, plan: WritePlan, options: WriteOptions) -> None:
    if media.kind not in ("CD-R", "CD-RW") or not media.blank:
        raise ValueError("Choose a blank CD-R or CD-RW")
    if media.capacity < plan.lead_out:
        raise ValueError("The project exceeds this disc's capacity")
    caps = media.capabilities
    if options.simulate and not caps.simulation:
        raise ValueError("This recorder cannot simulate this write")
    if options.speed_kbps and options.speed_kbps not in media.speeds:
        raise ValueError("The selected writing speed is unavailable")
    if plan.project.prefix and not caps.negative_prefix:
        raise ValueError("This recorder cannot preserve audio before sector zero")
    if any(t.indices for t in plan.tracks) and not caps.indices:
        raise ValueError("This recorder cannot write additional track indices")
    if any(t.metadata.index_one for t in plan.tracks) and not caps.recorded_pregaps:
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
        and not caps.cd_text
    ):
        raise ValueError("This recorder cannot write the project's CD-Text")
    if (
        (plan.project.catalog or any(t.metadata.isrc for t in plan.tracks))
        and options.codes
        and not caps.codes
    ):
        raise ValueError("This recorder cannot write the project's MCN or ISRC")
