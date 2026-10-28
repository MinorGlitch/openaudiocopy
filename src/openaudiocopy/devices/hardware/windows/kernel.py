"""Synchronous Windows class-device handles and bounded receive buffers."""

import ctypes
from typing import Protocol, runtime_checkable

from openaudiocopy.core.devices import DeviceError, DeviceErrorCode

from .abi import INVALID_HANDLE
from .errors import device_error
from .runtime import last_error, load_library


class KernelCalls(Protocol):
    def control(
        self,
        handle: int,
        command: int,
        payload: bytes,
        capacity: int,
        *,
        alignment: int = 1,
    ) -> bytes: ...

    def close(self, handle: int) -> None: ...


@runtime_checkable
class CommandKernelCalls(KernelCalls, Protocol):
    def open_commands(self, path: str) -> int: ...


class KernelApi:
    def __init__(self) -> None:
        self._dll = load_library("kernel32")
        self._dll.CreateFileW.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
        ]
        self._dll.CreateFileW.restype = ctypes.c_void_p
        self._dll.DeviceIoControl.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.c_void_p,
        ]
        self._dll.DeviceIoControl.restype = ctypes.c_int32
        self._dll.CloseHandle.argtypes = [ctypes.c_void_p]
        self._dll.CloseHandle.restype = ctypes.c_int32

    def open(self, path: str) -> int:
        return self._open(path, 0x80000000)

    def open_commands(self, path: str) -> int:
        # Buffered SCSI pass-through requires read/write access even for seek
        # and position commands. Ordinary audio retains its read-only handle.
        return self._open(path, 0xC0000000)

    def _open(self, path: str, access: int) -> int:
        handle = self._dll.CreateFileW(path, access, 3, None, 3, 0, None)
        if handle in (None, INVALID_HANDLE):
            raise device_error(last_error(), "Opening the optical drive")

        return int(handle)

    def control(
        self,
        handle: int,
        command: int,
        payload: bytes,
        capacity: int,
        *,
        alignment: int = 1,
    ) -> bytes:
        if not 0 < alignment <= 1024 * 1024 or alignment & (alignment - 1):
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE, "Invalid device buffer alignment"
            )
        source = ctypes.create_string_buffer(payload)
        destination = ctypes.create_string_buffer(capacity + alignment - 1)
        address = (ctypes.addressof(destination) + alignment - 1) & -alignment
        returned = ctypes.c_uint32()
        success = self._dll.DeviceIoControl(
            handle,
            command,
            source if payload else None,
            len(payload),
            address,
            capacity,
            ctypes.byref(returned),
            None,
        )
        if not success:
            raise device_error(last_error(), "Optical device command")
        if returned.value > capacity:
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE, "Device exceeded the receive buffer"
            )

        return ctypes.string_at(address, returned.value)

    def close(self, handle: int) -> None:
        if not self._dll.CloseHandle(handle):
            raise device_error(last_error(), "Closing the optical drive")
