"""Common sequential connection for native readers with media-change counters."""

from typing import Protocol, runtime_checkable

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode, TrayLockSession
from openaudiocopy.core.layout.subchannel import QPosition
from openaudiocopy.core.models.disc import DriveInfo
from openaudiocopy.core.models.drive_speed import DriveSpeed
from openaudiocopy.core.models.read_command import DEFAULT_METHOD, ReadMethod
from openaudiocopy.core.models.units import SectorAddress, SectorCount

from .capabilities import HardwareIdentity
from .interfaces import (
    AudioTransfer,
    MediaSnapshot,
    PositionConnection,
    SpeedConnection,
)
from .read_commands import EdgeForms
from .tray import TrayMechanism


class NativeReader(Protocol):
    def generation(self, cancel: CancellationToken) -> str: ...

    def toc(self, cancel: CancellationToken) -> bytes: ...

    def audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        c2: bool = False,
    ) -> bytes: ...

    def close(self) -> None: ...


@runtime_checkable
class NativeSubchannelReader(Protocol):
    def subchannel(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
    ) -> bytes: ...


@runtime_checkable
class NativeEdgeReader(Protocol):
    def edge_audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        c2: bool = False,
    ) -> bytes: ...


@runtime_checkable
class NativeMethodReader(Protocol):
    def use_read_method(
        self, method: ReadMethod, cancel: CancellationToken
    ) -> None: ...


@runtime_checkable
class NativeEdgeForms(Protocol):
    def edge_forms(self) -> EdgeForms: ...


@runtime_checkable
class NativeMetadataReader(Protocol):
    def cd_text(self, cancel: CancellationToken) -> bytes: ...

    def catalog(self, cancel: CancellationToken) -> str | None: ...

    def isrc(self, track_number: int, cancel: CancellationToken) -> str | None: ...


class SequentialConnection:
    def __init__(
        self,
        info: DriveInfo,
        reader: NativeReader,
        identity: HardwareIdentity | None = None,
    ) -> None:
        self._info = info
        self._reader = reader
        self._identity = identity
        self._snapshot: MediaSnapshot | None = None

    @property
    def info(self) -> DriveInfo:
        return self._info

    def identity(self, cancel: CancellationToken) -> HardwareIdentity | None:
        cancel.check()
        return self._identity

    def media(self, cancel: CancellationToken) -> MediaSnapshot:
        before = self._reader.generation(cancel)
        if not before:
            raise DeviceError(DeviceErrorCode.MEDIA_CHANGED, "Missing media generation")
        if self._snapshot is not None and before == self._snapshot.generation:
            # The native generation changes on reinsertion, even for the same TOC.
            # Only the immutable TOC is cached; lifetime is checked on every call.
            return self._snapshot

        toc = self._reader.toc(cancel)
        after = self._reader.generation(cancel)
        if not before or before != after:
            raise DeviceError(
                DeviceErrorCode.MEDIA_CHANGED, "Media changed while reading the TOC"
            )

        self._snapshot = MediaSnapshot(before, toc)
        return self._snapshot

    def media_generation(self, cancel: CancellationToken) -> str:
        return self._reader.generation(cancel)

    def read_audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
    ) -> AudioTransfer:
        if bypass_cache:
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED,
                "The native adapter does not provide this read feature",
            )

        if c2:
            return AudioTransfer(
                self._reader.audio(start, count, cancel, c2=True), c2_pointers=True
            )
        return AudioTransfer(self._reader.audio(start, count, cancel))

    def edge_forms(self) -> EdgeForms:
        if isinstance(self._reader, NativeEdgeForms):
            return self._reader.edge_forms()
        return EdgeForms()

    def use_read_method(self, method: ReadMethod, cancel: CancellationToken) -> None:
        if isinstance(self._reader, NativeMethodReader):
            self._reader.use_read_method(method, cancel)
        elif method != DEFAULT_METHOD:
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED,
                f"This drive path cannot read with Read command {method.label}",
            )

    def close(self) -> None:
        self._reader.close()

    def set_tray_locked(self, locked: bool, cancel: CancellationToken) -> None:
        if not isinstance(self._reader, TrayLockSession):
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED, "Drive tray locking is unavailable"
            )
        self._reader.set_tray_locked(locked, cancel)

    def set_tray(self, opened: bool, cancel: CancellationToken) -> None:
        if not isinstance(self._reader, TrayMechanism):
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED, "Tray control is unavailable"
            )
        self._reader.set_tray(opened, cancel)

    def read_speed(self, cancel: CancellationToken) -> DriveSpeed:
        if not isinstance(self._reader, SpeedConnection):
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED, "Drive speed queries are unavailable"
            )
        return self._reader.read_speed(cancel)

    def set_read_speed(self, kbps: int | None, cancel: CancellationToken) -> None:
        if not isinstance(self._reader, SpeedConnection):
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED, "Drive speed control is unavailable"
            )
        self._reader.set_read_speed(kbps, cancel)

    def read_edge_audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
    ) -> AudioTransfer:
        if bypass_cache or not isinstance(self._reader, NativeEdgeReader):
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED, "Native edge-read feature is unavailable"
            )
        return AudioTransfer(
            self._reader.edge_audio(start, count, cancel, c2=c2),
            c2_pointers=c2,
        )

    def _metadata_reader(self) -> NativeMetadataReader:
        if not isinstance(self._reader, NativeMetadataReader):
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED, "Disc metadata reading is unavailable"
            )
        return self._reader

    def read_cd_text(self, cancel: CancellationToken) -> bytes:
        return self._metadata_reader().cd_text(cancel)

    def read_catalog(self, cancel: CancellationToken) -> str | None:
        return self._metadata_reader().catalog(cancel)

    def read_isrc(self, track_number: int, cancel: CancellationToken) -> str | None:
        return self._metadata_reader().isrc(track_number, cancel)

    def read_subchannel(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
    ) -> bytes:
        if not isinstance(self._reader, NativeSubchannelReader):
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED,
                "Addressed subchannel reads are unavailable",
            )
        return self._reader.subchannel(start, count, cancel)

    def position_samples(
        self,
        start: SectorAddress,
        end: SectorAddress,
        cancel: CancellationToken,
        *,
        play: bool,
    ) -> tuple[QPosition, ...]:
        if not isinstance(self._reader, PositionConnection):
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED,
                "Current-position retrieval is unavailable",
            )
        return self._reader.position_samples(start, end, cancel, play=play)
