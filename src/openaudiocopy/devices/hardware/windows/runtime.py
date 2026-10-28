"""Load Windows-only ctypes entry points lazily, without Unix import side effects."""

import ctypes
import sys

from openaudiocopy.core.devices import DeviceError, DeviceErrorCode


def load_library(name: str) -> ctypes.CDLL:
    if ctypes.sizeof(ctypes.c_void_p) != 8:
        raise DeviceError(
            DeviceErrorCode.UNSUPPORTED, "This adapter requires 64-bit Windows"
        )
    if sys.platform == "win32":
        return ctypes.WinDLL(name, use_last_error=True)

    raise DeviceError(
        DeviceErrorCode.UNSUPPORTED, "Windows native APIs require Windows"
    )


def last_error() -> int:
    if sys.platform == "win32":
        return ctypes.get_last_error()

    raise DeviceError(
        DeviceErrorCode.UNSUPPORTED, "Windows native APIs require Windows"
    )
