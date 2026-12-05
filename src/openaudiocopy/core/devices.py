"""Device interfaces; scheduling and recovery do not belong in adapters."""

from contextlib import AbstractContextManager
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol, runtime_checkable

from .control import CancellationToken
from .models.disc import DiscLayout, DriveInfo
from .models.drive_speed import DriveSpeed
from .models.units import SectorAddress, SectorCount


class DeviceErrorCode(StrEnum):
    BUSY = "drive_busy"
    NO_MEDIA = "no_media"
    DISCONNECTED = "drive_disconnected"
    PERMISSION_DENIED = "drive_permission_denied"
    TIMEOUT = "drive_timeout"
    INVALID_RESPONSE = "invalid_device_response"
    CLOSED = "session_closed"
    MEDIA_CHANGED = "media_changed"
    READ_FAILED = "read_failed"
    OUT_OF_RANGE = "out_of_range"
    UNSUPPORTED = "unsupported_read_feature"
    # A disc is in the drive, but it is no audio CD: a DVD, or a blank or
    # unfinished CD-R.
    NOT_AUDIO = "not_audio_media"


class DeviceError(Exception):
    def __init__(self, code: DeviceErrorCode, message: str) -> None:
        super().__init__(message)

        self.code = code


class CachePreparationError(DeviceError):
    """A clearing command failed before any requested audio was acquired."""

    def __init__(
        self, cause: DeviceError, start: SectorAddress, count: SectorCount
    ) -> None:
        super().__init__(
            cause.code,
            f"Cache clearing at sector {start} ({count} sectors): {cause}",
        )
        self.start = start
        self.count = count


@dataclass(frozen=True, slots=True)
class ReadBlock:
    media_id: str
    start: SectorAddress
    pcm: bytes
    # An adapter must explicitly establish freshness. A request counter alone
    # does not confirm that the drive read new audio.
    acquisition_id: int | None = None
    fresh: bool = False
    # One nibble per stereo frame: bits 3..0 mark its four normalized PCM bytes.
    c2_masks: bytes | None = None


class ReadSession(Protocol):
    @property
    def layout(self) -> DiscLayout: ...

    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock: ...


class AudioDrive(Protocol):
    @property
    def info(self) -> DriveInfo: ...

    @property
    def layout(self) -> DiscLayout: ...

    def open(
        self, media_id: str, *, cancel: CancellationToken | None = None
    ) -> AbstractContextManager[ReadSession]: ...


@runtime_checkable
class EdgeReadSession(Protocol):
    """Optional edge reads with the same transfer and fresh-read requirements."""

    def read_edge(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock: ...


@runtime_checkable
class SpeedSession(Protocol):
    """Read-rate control. None selects the drive's automatic/optimal mode."""

    @property
    def selectable_read_speeds(self) -> tuple[int, ...] | None:
        """The drive's own rates as found by feature detection; None if unknown."""
        ...

    def read_speed(self, cancel: CancellationToken) -> DriveSpeed: ...

    def set_read_speed(self, kbps: int | None, cancel: CancellationToken) -> None: ...


@runtime_checkable
class TrayLockSession(Protocol):
    def set_tray_locked(self, locked: bool, cancel: CancellationToken) -> None: ...


@runtime_checkable
class EjectSession(Protocol):
    """Final operation: close the read handle and eject while retaining ownership."""

    def eject(self, cancel: CancellationToken) -> None: ...
