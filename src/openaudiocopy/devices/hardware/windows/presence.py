"""Query the selected live devnode and arrival identity without enumeration."""

import ctypes

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode

from .abi import LAST_ARRIVAL
from .discovery import WindowsDevice
from .runtime import load_library


class DevicePresence:
    def __init__(self) -> None:
        self._dll = load_library("cfgmgr32")
        pointer, dword = ctypes.c_void_p, ctypes.c_uint32
        self._dll.CM_Locate_DevNodeW.argtypes = [pointer, pointer, dword]
        self._dll.CM_Locate_DevNodeW.restype = dword
        self._dll.CM_Get_DevNode_PropertyW.argtypes = [
            dword,
            pointer,
            pointer,
            pointer,
            pointer,
            dword,
        ]
        self._dll.CM_Get_DevNode_PropertyW.restype = dword

    @staticmethod
    def _check_result(result: int) -> None:
        if result:
            code = DeviceErrorCode.READ_FAILED
            if result in (0x05, 0x0D, 0x24):  # Invalid/absent/removed devnode.
                code = DeviceErrorCode.DISCONNECTED
            raise DeviceError(code, f"Device lifetime query failed: {result:#x}")

    def check(self, device: WindowsDevice, cancel: CancellationToken) -> None:
        cancel.check()
        instance = device.identifier.removeprefix("windows:")
        if (
            not device.identifier.startswith("windows:")
            or not instance
            or "\0" in instance
        ):
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE, "Missing device instance identity"
            )
        if device.arrival is None:
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED,
                "Windows did not provide the optical drive's arrival identity",
            )
        # Use an explicit UTF-16 buffer so ABI tests also run on non-Windows hosts.
        text = ctypes.create_string_buffer((instance + "\0").encode("utf-16-le"))
        node = ctypes.c_uint32()
        self._check_result(self._dll.CM_Locate_DevNodeW(ctypes.byref(node), text, 0))
        cancel.check()

        value, kind, size = ctypes.c_uint64(), ctypes.c_uint32(), ctypes.c_uint32(8)
        self._check_result(
            self._dll.CM_Get_DevNode_PropertyW(
                node.value,
                ctypes.byref(LAST_ARRIVAL),
                ctypes.byref(kind),
                ctypes.byref(value),
                ctypes.byref(size),
                0,
            )
        )
        cancel.check()
        if kind.value != 0x10 or size.value != 8 or value.value == 0:
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE, "Invalid device arrival identity"
            )
        if value.value != device.arrival:
            raise DeviceError(
                DeviceErrorCode.MEDIA_CHANGED, "Optical drive reconnected"
            )
