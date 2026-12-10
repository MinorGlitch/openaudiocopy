"""Translate Win32 errors without depending on the host's errno constants."""

from openaudiocopy.core.devices import DeviceError, DeviceErrorCode

from ..scsi_sense import UnrecoveredReadError

# The CD-ROM class driver keeps a failed command's sense data and returns a
# status chosen from it, which reaches the caller as a Win32 error. A medium
# error becomes ERROR_CRC whatever its additional sense code, and the driver
# does not tell deferred errors apart, so it counts as an error of the command
# that returned it. An illegal request becomes ERROR_INVALID_FUNCTION, except
# an address out of range, which becomes ERROR_SECTOR_NOT_FOUND.
ERROR_CRC = 23
ERROR_SECTOR_NOT_FOUND = 27

_CODES = {
    1: DeviceErrorCode.UNSUPPORTED,
    2: DeviceErrorCode.DISCONNECTED,
    3: DeviceErrorCode.DISCONNECTED,
    5: DeviceErrorCode.PERMISSION_DENIED,
    21: DeviceErrorCode.NO_MEDIA,
    ERROR_SECTOR_NOT_FOUND: DeviceErrorCode.UNSUPPORTED,
    32: DeviceErrorCode.BUSY,
    50: DeviceErrorCode.UNSUPPORTED,
    55: DeviceErrorCode.DISCONNECTED,
    433: DeviceErrorCode.DISCONNECTED,
    0xE000020B: DeviceErrorCode.DISCONNECTED,  # ERROR_NO_SUCH_DEVINST
    121: DeviceErrorCode.TIMEOUT,
    170: DeviceErrorCode.BUSY,
    1110: DeviceErrorCode.MEDIA_CHANGED,
    1111: DeviceErrorCode.MEDIA_CHANGED,
    1112: DeviceErrorCode.NO_MEDIA,
    1167: DeviceErrorCode.DISCONNECTED,
    1460: DeviceErrorCode.TIMEOUT,
}


def device_error(number: int, operation: str) -> DeviceError:
    message = f"{operation} failed (Windows error {number})"
    if number == ERROR_CRC:
        # The same meaning as an unrecovered read in the drive's sense data.
        return UnrecoveredReadError(
            DeviceErrorCode.READ_FAILED,
            f"{operation} failed: the drive reported a medium error "
            f"(Windows error {number})",
        )

    return DeviceError(_CODES.get(number, DeviceErrorCode.READ_FAILED), message)
