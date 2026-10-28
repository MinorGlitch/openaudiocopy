"""Common sequential connection for native readers with media-change counters."""

from typing import Protocol, runtime_checkable

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.layout.subchannel import QPosition
from openaudiocopy.core.models.disc import DriveInfo
from openaudiocopy.core.models.units import SectorAddress, SectorCount

from .capabilities import HardwareIdentity
from .contracts import AudioTransfer, MediaSnapshot, PositionConnection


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

    def close(self) -> None:
        self._reader.close()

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
