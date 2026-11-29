"""Device interfaces; scheduling and recovery do not belong in adapters."""

from collections.abc import Callable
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
    STALLED = "drive_read_stalled"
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
    # Whole-frame checks reject any bit; fragment mapping can use a clean word.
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


@dataclass(frozen=True, slots=True)
class ReadRequest:
    start: SectorAddress
    count: SectorCount


def validate_read_group(requests: tuple[ReadRequest, ...]) -> None:
    """A group is a bounded forward sweep, allowing adjacent packet overlap."""
    if not 1 <= len(requests) <= 8:
        raise ValueError("A read group requires one to eight packets")
    previous = None
    for request in requests:
        if (
            type(request.start) is not int
            or type(request.count) is not int
            or not 1 <= request.count <= 64
        ):
            raise ValueError("Invalid grouped audio request")
        if previous is not None and not (
            previous.start < request.start <= previous.start + previous.count
            and previous.start + previous.count <= request.start + request.count
        ):
            raise ValueError("Grouped requests must advance through adjacent audio")
        previous = request


@runtime_checkable
class GroupReadSession(Protocol):
    """One bounded acquisition, with checkpoints around every native packet.

    Members may share an acquisition ID. They are never independent observations
    of their overlapping samples. A failure stops the group before later packets.
    Callbacks must not issue drive commands while the group owns the session.
    """

    @property
    def group_read_limit(self) -> int: ...

    def read_group(
        self,
        requests: tuple[ReadRequest, ...],
        cancel: CancellationToken,
        *,
        before_read: Callable[[int], None],
        received: Callable[[int, ReadBlock], None],
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> None: ...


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
    def allowed_read_speeds(self) -> tuple[int | None, ...] | None:
        """None is unrestricted; otherwise requests must fit the reading policy."""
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
