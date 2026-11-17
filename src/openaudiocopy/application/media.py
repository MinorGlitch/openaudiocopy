"""Refresh a selected drive without replacing a still-current loaded disc."""

from dataclasses import dataclass

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.devices.hardware.service import HardwareService


@dataclass(frozen=True, slots=True)
class MediaUpdate:
    drive: HardwareDrive | None = None
    error: DeviceErrorCode | None = None
    message: str = ""


def check_disc(
    hardware: HardwareService,
    identifier: str,
    current: HardwareDrive | None,
    cancel: CancellationToken,
) -> MediaUpdate:
    try:
        return MediaUpdate(drive=hardware.load(identifier, cancel, current=current))
    except DeviceError as error:
        return MediaUpdate(error=error.code, message=str(error))
