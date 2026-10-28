"""macOS supplies raw CD data and media identity, never recovery decisions."""

from collections.abc import Callable

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.disc import DriveInfo
from openaudiocopy.core.models.units import SectorAddress, SectorCount

from ..capabilities import HardwareIdentity, native_identity
from ..contracts import AudioTransfer, DeviceListing, MediaSnapshot
from .ioctl import NativeCd
from .presence import MediaPresence
from .registry import RegistryDrive, read_registry

RegistryReader = Callable[[CancellationToken], tuple[RegistryDrive, ...]]


def _info(drive: RegistryDrive) -> DriveInfo:
    return DriveInfo(
        drive.identifier, drive.name, False, max_read_sectors=SectorCount(64)
    )


class MacOSBackend:
    def __init__(
        self,
        registry: RegistryReader = read_registry,
        opener: Callable[[str], NativeCd] = NativeCd.open,
    ) -> None:
        self._registry = registry
        self._opener = opener
        self._presence: MediaPresence | None = None

    def discover(self, cancel: CancellationToken) -> tuple[DeviceListing, ...]:
        return tuple(
            DeviceListing(_info(drive), drive.generation is not None)
            for drive in self._registry(cancel)
        )

    def connect(self, identifier: str, cancel: CancellationToken) -> MacOSConnection:
        cancel.check()
        drive = next(
            (
                drive
                for drive in self._registry(cancel)
                if drive.identifier == identifier
            ),
            None,
        )
        if drive is None:
            raise DeviceError(
                DeviceErrorCode.DISCONNECTED, "The selected drive is disconnected"
            )

        if drive.bsd_name is None or drive.generation is None:
            raise DeviceError(
                DeviceErrorCode.NO_MEDIA, "The selected drive has no CD media"
            )

        checker = None
        if self._registry is read_registry:
            if self._presence is None:
                self._presence = MediaPresence()
            checker = self._presence.check
        native = self._opener(f"/dev/r{drive.bsd_name}")
        return MacOSConnection(drive, native, self._registry, checker)


class MacOSConnection:
    def __init__(
        self,
        drive: RegistryDrive,
        native: NativeCd,
        registry: RegistryReader,
        check_presence: Callable[[RegistryDrive, CancellationToken], None]
        | None = None,
    ) -> None:
        self._drive = drive
        self._native = native
        self._registry = registry
        self._check_presence = check_presence
        self._snapshot: MediaSnapshot | None = None

    @property
    def info(self) -> DriveInfo:
        return _info(self._drive)

    def identity(self, cancel: CancellationToken) -> HardwareIdentity | None:
        self._check_generation(cancel)
        return native_identity(
            self._drive.identifier,
            self._drive.name,
            self._drive.firmware,
            "darwin-cd-ioctl-v1",
        )

    def _check_generation(self, cancel: CancellationToken) -> None:
        if self._check_presence is not None:
            self._check_presence(self._drive, cancel)
            return
        current = next(
            (
                drive
                for drive in self._registry(cancel)
                if drive.identifier == self.info.identifier
            ),
            None,
        )
        if current is None:
            raise DeviceError(
                DeviceErrorCode.DISCONNECTED, "The optical drive was disconnected"
            )

        if (
            current.generation != self._drive.generation
            or current.bsd_name != self._drive.bsd_name
            or current.firmware != self._drive.firmware
        ):
            raise DeviceError(
                DeviceErrorCode.MEDIA_CHANGED, "CD media was removed or replaced"
            )

    def media(self, cancel: CancellationToken) -> MediaSnapshot:
        self._check_generation(cancel)
        if self._snapshot is not None:
            return self._snapshot
        toc = self._native.toc(cancel)
        self._check_generation(cancel)
        assert self._drive.generation is not None
        self._snapshot = MediaSnapshot(self._drive.generation, toc)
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
                "macOS CD ioctl does not establish these read capabilities",
            )

        # MMC CDDA words are little endian. The BSD request offers no cache
        # invalidation evidence, so a successful command is not a fresh vote.
        return AudioTransfer(
            self._native.audio(start, count, cancel, c2=c2), c2_pointers=c2
        )

    def read_subchannel(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
    ) -> bytes:
        return self._native.subchannel(start, count, cancel)

    def read_cd_text(self, cancel: CancellationToken) -> bytes:
        return self._native.cd_text(cancel)

    def read_catalog(self, cancel: CancellationToken) -> str | None:
        return self._native.catalog(cancel)

    def read_isrc(self, track_number: int, cancel: CancellationToken) -> str | None:
        return self._native.isrc(track_number, cancel)

    def close(self) -> None:
        self._native.close()
