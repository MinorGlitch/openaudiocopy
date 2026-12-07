"""macOS supplies raw CD data and media identity, never recovery decisions."""

import logging
import subprocess
from collections.abc import Callable
from functools import lru_cache
from uuid import uuid4

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.disc import DriveInfo
from openaudiocopy.core.models.drive_speed import DriveSpeed
from openaudiocopy.core.models.read_command import DEFAULT_METHOD, ReadMethod
from openaudiocopy.core.models.units import SectorAddress, SectorCount

from ..capabilities import HardwareIdentity, native_identity
from ..interfaces import AudioTransfer, DeviceListing, MediaSnapshot
from ..read_commands import EdgeForms
from .direct import DirectCd, check_read_method, optical_error
from .insertion import Insertions
from .ioctl import NativeCd
from .presence import MediaPresence
from .registry import RegistryDrive, read_registry
from .tray import move_tray


@lru_cache(maxsize=1)
def _boot_id() -> str:
    # IORegistry entry IDs can be reused after reboot. Never assign an old
    # connection nickname to a new unit just because its numeric ID repeats.
    try:
        value = (
            subprocess.check_output(
                ["/usr/sbin/sysctl", "-n", "kern.bootsessionuuid"],
                timeout=2,
                stderr=subprocess.DEVNULL,
            )
            .decode("ascii")
            .strip()
        )
        if value:
            return value
    except OSError, ValueError, subprocess.SubprocessError:
        pass
    return str(uuid4())


RegistryReader = Callable[[CancellationToken], tuple[RegistryDrive, ...]]
DirectOpener = Callable[[RegistryDrive], DirectCd]


def _open_direct(drive: RegistryDrive) -> DirectCd:
    from openaudiocopy_optical import MacOSDrive, OpticalError

    try:
        owner = MacOSDrive(int(drive.identifier.removeprefix("macos:")))
    except OpticalError as error:
        raise optical_error(error) from error
    return DirectCd(owner)


def _info(drive: RegistryDrive) -> DriveInfo:
    return DriveInfo(
        drive.identifier, drive.name, False, max_read_sectors=SectorCount(64)
    )


class MacOSBackend:
    def __init__(
        self,
        registry: RegistryReader = read_registry,
        opener: Callable[[str], NativeCd] = NativeCd.open,
        tray_control: Callable[
            [RegistryDrive, bool, CancellationToken], None
        ] = move_tray,
        *,
        direct_opener: DirectOpener | None = _open_direct,
    ) -> None:
        self._registry = registry
        self._opener = opener
        self._tray_control = tray_control
        self._presence: MediaPresence | None = None
        self._direct_opener = direct_opener
        self._insertions = Insertions()

    @property
    def _transport(self) -> str:
        if self._direct_opener is not None:
            return "darwin-scsi-task-v1"
        return "darwin-cd-ioctl-v1"

    def set_tray(
        self,
        identifier: str,
        cancel: CancellationToken,
        *,
        opened: bool,
        generation: str | None,
    ) -> None:
        cancel.check()
        drive = next(
            (d for d in self._registry(cancel) if d.identifier == identifier), None
        )
        if drive is None:
            raise DeviceError(
                DeviceErrorCode.DISCONNECTED, "Optical drive disconnected"
            )
        if generation is not None and self._insertions.generation(drive) != generation:
            raise DeviceError(
                DeviceErrorCode.MEDIA_CHANGED, "CD was removed or replaced"
            )
        # No raw handle remains open here. DiscRecording requests a normal
        # unmount and refuses eject when another application prevents it.
        self._tray_control(drive, opened, cancel)

    def discover(self, cancel: CancellationToken) -> tuple[DeviceListing, ...]:
        drives = self._registry(cancel)
        self._insertions.disconnected({drive.identifier for drive in drives})
        for drive in drives:
            self._insertions.generation(drive)
        return tuple(
            DeviceListing(
                _info(drive),
                drive.generation is not None,
                naming_id=f"{_boot_id()}:{drive.identifier}",
            )
            for drive in drives
        )

    def drive_identity(
        self, identifier: str, cancel: CancellationToken
    ) -> HardwareIdentity | None:
        drive = next(
            (d for d in self._registry(cancel) if d.identifier == identifier), None
        )
        if drive is None:
            raise DeviceError(DeviceErrorCode.DISCONNECTED, "Drive disconnected")
        return native_identity(
            model=drive.name,
            firmware=drive.firmware,
            transport=self._transport,
            connection=drive.connection,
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
        return MacOSConnection(
            drive,
            native,
            self._registry,
            checker,
            generation=self._insertions.generation(drive),
            direct_opener=self._direct_opener,
            released=self._insertions.released,
        )


class MacOSConnection:
    def __init__(
        self,
        drive: RegistryDrive,
        native: NativeCd,
        registry: RegistryReader,
        check_presence: Callable[[RegistryDrive, CancellationToken], None]
        | None = None,
        *,
        generation: str | None = None,
        direct_opener: DirectOpener | None = None,
        released: Callable[[RegistryDrive, int | None], None] | None = None,
    ) -> None:
        self._drive = drive
        self._native = native
        self._registry = registry
        self._check_presence = check_presence
        self._snapshot: MediaSnapshot | None = None
        self._generation = generation or drive.generation
        self._direct_opener = direct_opener
        self._released = released
        self._direct: DirectCd | None = None
        self._closed = False
        self._read_method = DEFAULT_METHOD

    def _reader(self) -> NativeCd | DirectCd:
        return self._direct if self._direct is not None else self._native

    def _take_ownership(self, cancel: CancellationToken) -> None:
        if self._direct_opener is None or self._direct is not None:
            return
        self._check_generation(cancel)
        # Cache the original TOC before exclusive access removes IOCDMedia.
        self.media(cancel)
        self._native.close()
        try:
            self._direct = self._direct_opener(self._drive)
            assert self._drive.generation is not None
            assert self._drive.bsd_name is not None
            self._direct.acquire(
                int(self._drive.generation), self._drive.bsd_name, cancel
            )
            if self._read_method != DEFAULT_METHOD:
                self._direct.use_read_method(self._read_method, cancel)
        except BaseException:
            if self._direct is None:
                self._closed = True
            else:
                self.close()
            raise

    @property
    def info(self) -> DriveInfo:
        return _info(self._drive)

    def edge_forms(self) -> EdgeForms:
        """The ioctl path lets the kernel choose the form, so only the direct
        path reports one."""
        if self._direct is not None:
            return self._direct.edge_forms()
        return EdgeForms()

    def use_read_method(self, method: ReadMethod, cancel: CancellationToken) -> None:
        """Read audio with this method, on whichever reader reads audio.

        With direct access, audio is read only after taking ownership, so a
        method chosen before then is checked now and applied once owned.
        """
        cancel.check()
        if self._closed:
            raise DeviceError(DeviceErrorCode.CLOSED, "The drive session is closed")

        if self._direct is not None:
            self._direct.use_read_method(method, cancel)
        elif self._direct_opener is not None:
            check_read_method(method)
        else:
            self._native.use_read_method(method, cancel)
        self._read_method = method

    def identity(self, cancel: CancellationToken) -> HardwareIdentity | None:
        self._check_generation(cancel)
        return native_identity(
            model=self._drive.name,
            firmware=self._drive.firmware,
            transport=(
                "darwin-scsi-task-v1" if self._direct_opener else "darwin-cd-ioctl-v1"
            ),
            connection=self._drive.connection,
        )

    def _check_generation(self, cancel: CancellationToken) -> None:
        cancel.check()
        if self._closed:
            raise DeviceError(DeviceErrorCode.CLOSED, "The drive session is closed")
        if self._direct is not None:
            if not self._direct.media_unchanged:
                raise DeviceError(
                    DeviceErrorCode.MEDIA_CHANGED, "CD was removed, replaced or reset"
                )
            return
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
        assert self._generation is not None
        self._snapshot = MediaSnapshot(self._generation, toc)
        return self._snapshot

    def media_generation(self, cancel: CancellationToken) -> str:
        self._check_generation(cancel)
        assert self._generation is not None
        return self._generation

    def read_audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
    ) -> AudioTransfer:
        return self._read_audio(
            start,
            count,
            cancel,
            bypass_cache=bypass_cache,
            c2=c2,
            edge=False,
        )

    def read_edge_audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
    ) -> AudioTransfer:
        return self._read_audio(
            start,
            count,
            cancel,
            bypass_cache=bypass_cache,
            c2=c2,
            edge=True,
        )

    def _read_audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
        edge: bool,
    ) -> AudioTransfer:
        if bypass_cache:
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED,
                "The adapter does not provide native audio-cache invalidation",
            )

        self._take_ownership(cancel)
        # Ownership and command completion do not establish a fresh acquisition.
        # The shared hardware session still applies the measured cache rule.
        reader = self._reader()
        read = reader.edge_audio if edge else reader.audio
        return AudioTransfer(read(start, count, cancel, c2=c2), c2_pointers=c2)

    def read_subchannel(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
    ) -> bytes:
        self._take_ownership(cancel)
        return self._reader().subchannel(start, count, cancel)

    def read_speed(self, cancel: CancellationToken) -> DriveSpeed:
        self._take_ownership(cancel)
        return self._reader().read_speed(cancel)

    def set_read_speed(self, kbps: int | None, cancel: CancellationToken) -> None:
        self._take_ownership(cancel)
        self._reader().set_read_speed(kbps, cancel)

    def read_cd_text(self, cancel: CancellationToken) -> bytes:
        return self._reader().cd_text(cancel)

    def read_catalog(self, cancel: CancellationToken) -> str | None:
        return self._reader().catalog(cancel)

    def read_isrc(self, track_number: int, cancel: CancellationToken) -> str | None:
        return self._reader().isrc(track_number, cancel)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._direct is None:
            self._native.close()
            return

        replacement = None
        try:
            replacement = self._direct.close()
        finally:
            if self._released is not None:
                self._released(self._drive, replacement)
        if self._direct.cleanup_error:
            logging.getLogger(__name__).warning(
                "Optical drive cleanup: %s", self._direct.cleanup_error
            )
