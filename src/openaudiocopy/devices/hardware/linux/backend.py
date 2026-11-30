"""Linux discovery and connections implement the shared hardware interfaces."""

from collections.abc import Callable

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.disc import DriveInfo
from openaudiocopy.core.models.units import SectorCount

from ..capabilities import native_identity
from ..connection import NativeReader, SequentialConnection
from ..interfaces import DeviceListing
from ..tray import move_tray
from .discovery import LinuxDevice, discover_devices
from .native import NativeCd


def _info(device: LinuxDevice) -> DriveInfo:
    return DriveInfo(
        device.identifier, device.name, False, max_read_sectors=SectorCount(64)
    )


class LinuxBackend:
    def set_tray(
        self,
        identifier: str,
        cancel: CancellationToken,
        *,
        opened: bool,
        generation: str | None,
    ) -> None:
        move_tray(
            self.connect(identifier, cancel),
            cancel,
            opened=opened,
            generation=generation,
        )

    def __init__(
        self,
        discover: Callable[
            [CancellationToken], tuple[LinuxDevice, ...]
        ] = discover_devices,
        opener: Callable[[LinuxDevice], NativeReader] = NativeCd.open,
    ) -> None:
        self._discover, self._opener = discover, opener

    def discover(self, cancel: CancellationToken) -> tuple[DeviceListing, ...]:
        listings = []
        for device in self._discover(cancel):
            cancel.check()
            reader = None
            try:
                reader = self._opener(device)
                reader.generation(cancel)
                listings.append(DeviceListing(_info(device), True))
            except DeviceError as error:
                reason = "" if error.code == DeviceErrorCode.NO_MEDIA else str(error)
                listings.append(DeviceListing(_info(device), False, reason))
            finally:
                if reader is not None:
                    reader.close()
        return tuple(listings)

    def connect(
        self, identifier: str, cancel: CancellationToken
    ) -> SequentialConnection:
        device = next(
            (
                device
                for device in self._discover(cancel)
                if device.identifier == identifier
            ),
            None,
        )
        if device is None:
            raise DeviceError(
                DeviceErrorCode.DISCONNECTED,
                "The selected optical drive is disconnected",
            )
        cancel.check()
        identity = native_identity(
            model=device.name,
            firmware=device.firmware,
            transport="linux-sgio-cdda-v1",
            connection=device.connection,
        )
        return SequentialConnection(_info(device), self._opener(device), identity)
