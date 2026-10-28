"""Small device contracts; scheduling and recovery do not belong in adapters."""

from contextlib import AbstractContextManager
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from .control import CancellationToken
from .models.disc import DiscLayout, DriveInfo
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
    UNRESOLVED = "unresolved_audio"


class DeviceError(Exception):
    def __init__(self, code: DeviceErrorCode, message: str) -> None:
        super().__init__(message)

        self.code = code


@dataclass(frozen=True, slots=True)
class ReadBlock:
    media_id: str
    start: SectorAddress
    pcm: bytes
    # An adapter must explicitly establish freshness. A request counter alone
    # is not evidence that the drive acquired new audio.
    acquisition_id: int | None = None
    fresh: bool = False
    # One normalized flag per stereo frame; any flagged channel makes it suspect.
    c2_errors: bytes | None = None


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
