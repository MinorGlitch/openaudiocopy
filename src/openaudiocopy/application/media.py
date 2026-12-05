"""Refresh a selected drive without replacing a still-current loaded disc."""

from dataclasses import dataclass

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.devices.hardware.capabilities import HardwareIdentity
from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.devices.hardware.service import HardwareService


@dataclass(frozen=True, slots=True)
class MediaUpdate:
    drive: HardwareDrive | None = None
    error: DeviceErrorCode | None = None
    message: str = ""
    # The drive's own identity, which its saved settings are kept under. It is
    # read without a disc, so an empty drive or a blank CD-R has one too.
    identity: HardwareIdentity | None = None


def check_disc(
    hardware: HardwareService,
    identifier: str,
    current: HardwareDrive | None,
    cancel: CancellationToken,
    *,
    known: HardwareIdentity | None = None,
) -> MediaUpdate:
    """Load the drive's audio CD; without one, still say which drive it is.

    known is the identity already read for this drive, so it is not asked for
    again on every check.
    """
    try:
        drive = hardware.load(identifier, cancel, current=current)
    except DeviceError as error:
        identity = known
        if identity is None and error.code != DeviceErrorCode.DISCONNECTED:
            try:
                identity = hardware.identity(identifier, cancel)
            except DeviceError:
                identity = None
        return MediaUpdate(error=error.code, message=str(error), identity=identity)
    return MediaUpdate(drive=drive, identity=drive.identity)
