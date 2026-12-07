"""OS adapters supply observations; the shared layer validates their meaning."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol, runtime_checkable

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.layout.subchannel import QPosition
from openaudiocopy.core.models.disc import DriveInfo
from openaudiocopy.core.models.drive_speed import DriveSpeed
from openaudiocopy.core.models.read_command import ReadMethod
from openaudiocopy.core.models.units import SectorAddress, SectorCount

from .capabilities import HardwareIdentity
from .read_commands import EdgeForms


class ByteOrder(StrEnum):
    LITTLE = "little"
    BIG = "big"


@dataclass(frozen=True, slots=True)
class DeviceListing:
    info: DriveInfo
    media_present: bool
    unavailable_reason: str = ""
    naming_id: str = ""


@dataclass(frozen=True, slots=True)
class MediaSnapshot:
    # Must change on reinsertion, including another disc with an identical TOC.
    generation: str
    # MMC full TOC, format 2, binary MSF, exact transferred length.
    toc: bytes


@dataclass(frozen=True, slots=True)
class AudioTransfer:
    data: bytes
    byte_order: ByteOrder = ByteOrder.LITTLE
    # If true: each 2352-byte sector is followed by 294 C2 pointer bytes.
    c2_pointers: bool = False
    # Only true when the adapter confirms a new physical read.
    fresh: bool = False


class HardwareConnection(Protocol):
    @property
    def info(self) -> DriveInfo: ...

    def identity(self, cancel: CancellationToken) -> HardwareIdentity | None: ...

    def media(self, cancel: CancellationToken) -> MediaSnapshot: ...

    def read_audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
    ) -> AudioTransfer: ...

    def close(self) -> None: ...


class HardwareBackend(Protocol):
    def discover(self, cancel: CancellationToken) -> tuple[DeviceListing, ...]: ...

    def connect(
        self, identifier: str, cancel: CancellationToken
    ) -> HardwareConnection: ...


@runtime_checkable
class EdgeConnection(Protocol):
    def read_edge_audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
    ) -> AudioTransfer: ...


@runtime_checkable
class EdgeFormConnection(Protocol):
    """Optional report of the READ CD form the drive answered at each edge."""

    def edge_forms(self) -> EdgeForms: ...


@runtime_checkable
class ReadMethodConnection(Protocol):
    """Optional choice of the command that reads audio."""

    def use_read_method(
        self, method: ReadMethod, cancel: CancellationToken
    ) -> None: ...


@runtime_checkable
class SubchannelConnection(Protocol):
    """Optional addressed raw P-W reads; success does not imply audio freshness."""

    def read_subchannel(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
    ) -> bytes: ...


@runtime_checkable
class PositionConnection(Protocol):
    def position_samples(
        self,
        start: SectorAddress,
        end: SectorAddress,
        cancel: CancellationToken,
        *,
        play: bool,
    ) -> tuple[QPosition, ...]: ...


@runtime_checkable
class MetadataConnection(Protocol):
    """Disc metadata acquisition; None means an explicitly invalid identifier bit."""

    def read_cd_text(self, cancel: CancellationToken) -> bytes: ...

    def read_catalog(self, cancel: CancellationToken) -> str | None: ...

    def read_isrc(self, track_number: int, cancel: CancellationToken) -> str | None: ...


@runtime_checkable
class SpeedConnection(Protocol):
    def read_speed(self, cancel: CancellationToken) -> DriveSpeed: ...

    def set_read_speed(self, kbps: int | None, cancel: CancellationToken) -> None: ...


@runtime_checkable
class TrayBackend(Protocol):
    def set_tray(
        self,
        identifier: str,
        cancel: CancellationToken,
        *,
        opened: bool,
        generation: str | None,
    ) -> None: ...


@runtime_checkable
class MediaGeneration(Protocol):
    def media_generation(self, cancel: CancellationToken) -> str: ...


@runtime_checkable
class IdentityBackend(Protocol):
    def drive_identity(
        self, identifier: str, cancel: CancellationToken
    ) -> HardwareIdentity | None: ...
