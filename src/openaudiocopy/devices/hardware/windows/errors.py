"""Translate Win32 errors without depending on the host's errno constants."""

from openaudiocopy.core.devices import DeviceError, DeviceErrorCode


def device_error(number: int, operation: str) -> DeviceError:
    code = {
        1: DeviceErrorCode.UNSUPPORTED,
        2: DeviceErrorCode.DISCONNECTED,
        3: DeviceErrorCode.DISCONNECTED,
        5: DeviceErrorCode.PERMISSION_DENIED,
        21: DeviceErrorCode.NO_MEDIA,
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
    }.get(number, DeviceErrorCode.READ_FAILED)
    return DeviceError(code, f"{operation} failed (Windows error {number})")
