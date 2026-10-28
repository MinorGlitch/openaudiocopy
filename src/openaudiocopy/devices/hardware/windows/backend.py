"""Windows discovery and connections implement the shared hardware contracts."""

from collections.abc import Callable
from typing import Protocol

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.disc import DriveInfo
from openaudiocopy.core.models.units import SectorCount

from ..capabilities import HardwareIdentity
from ..connection import NativeReader, SequentialConnection
from ..contracts import DeviceListing
from .discovery import WindowsDevice, discover_devices
from .native import NativeCd


class WindowsReader(NativeReader, Protocol):
    def identity(self, cancel: CancellationToken) -> HardwareIdentity | None: ...


def _info(device: WindowsDevice) -> DriveInfo:
    return DriveInfo(
        device.identifier, device.name, False, max_read_sectors=SectorCount(64)
    )


class WindowsBackend:
    def __init__(
        self,
        discover: Callable[
            [CancellationToken], tuple[WindowsDevice, ...]
        ] = discover_devices,
        opener: Callable[[WindowsDevice], WindowsReader] = NativeCd.open,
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
            (item for item in self._discover(cancel) if item.identifier == identifier),
            None,
        )
        if device is None:
            raise DeviceError(
                DeviceErrorCode.DISCONNECTED,
                "The selected optical drive is disconnected",
            )
        cancel.check()
        reader = self._opener(device)
        try:
            identity = reader.identity(cancel)
            return SequentialConnection(_info(device), reader, identity)
        except BaseException:
            reader.close()
            raise
