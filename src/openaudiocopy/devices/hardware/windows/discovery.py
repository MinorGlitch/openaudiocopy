"""Enumerate optical interfaces by PnP identity, without assuming drive letters."""

import ctypes
from dataclasses import dataclass

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode

from .abi import (
    CDROM_INTERFACE,
    INVALID_HANDLE,
    LAST_ARRIVAL,
    DeviceInfoData,
    DeviceInterfaceData,
)
from .errors import device_error
from .runtime import last_error, load_library


@dataclass(frozen=True, slots=True)
class WindowsDevice:
    identifier: str
    name: str
    path: str
    arrival: int | None


def wide_string(data: bytes) -> str:
    for end in range(0, len(data) - 1, 2):
        if data[end : end + 2] == b"\0\0":
            try:
                return data[:end].decode("utf-16-le", errors="strict")
            except UnicodeError as error:
                raise DeviceError(
                    DeviceErrorCode.INVALID_RESPONSE, "Invalid Windows device string"
                ) from error

    raise DeviceError(
        DeviceErrorCode.INVALID_RESPONSE, "Unterminated Windows device string"
    )


class SetupApi:
    def __init__(self) -> None:
        self._dll = load_library("setupapi")
        pointer = ctypes.c_void_p
        dword = ctypes.c_uint32
        signatures = {
            "SetupDiGetClassDevsW": ([pointer, pointer, pointer, dword], pointer),
            "SetupDiEnumDeviceInterfaces": (
                [pointer, pointer, pointer, dword, pointer],
                ctypes.c_int32,
            ),
            "SetupDiGetDeviceInterfaceDetailW": (
                [pointer, pointer, pointer, dword, pointer, pointer],
                ctypes.c_int32,
            ),
            "SetupDiGetDeviceInstanceIdW": (
                [pointer, pointer, pointer, dword, pointer],
                ctypes.c_int32,
            ),
            "SetupDiGetDeviceRegistryPropertyW": (
                [pointer, pointer, dword, pointer, pointer, dword, pointer],
                ctypes.c_int32,
            ),
            "SetupDiGetDevicePropertyW": (
                [pointer, pointer, pointer, pointer, pointer, dword, pointer, dword],
                ctypes.c_int32,
            ),
            "SetupDiDestroyDeviceInfoList": ([pointer], ctypes.c_int32),
        }
        for name, (arguments, result) in signatures.items():
            function = getattr(self._dll, name)
            function.argtypes = arguments
            function.restype = result

    def _instance(self, handle: int, info: DeviceInfoData) -> str:
        buffer = ctypes.create_string_buffer(8192)
        length = ctypes.c_uint32()
        if not self._dll.SetupDiGetDeviceInstanceIdW(
            handle, ctypes.byref(info), buffer, 4096, ctypes.byref(length)
        ):
            raise device_error(last_error(), "Reading optical device identity")
        if not 1 <= length.value <= 4096:
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE, "Invalid device identity length"
            )

        result = wide_string(buffer.raw[: length.value * 2])
        if not result:
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE, "Missing optical device identity"
            )
        return result

    def _name(self, handle: int, info: DeviceInfoData) -> str:
        for property_id in (12, 0):  # SPDRP_FRIENDLYNAME, then SPDRP_DEVICEDESC.
            buffer = ctypes.create_string_buffer(8192)
            kind, length = ctypes.c_uint32(), ctypes.c_uint32()
            if not self._dll.SetupDiGetDeviceRegistryPropertyW(
                handle,
                ctypes.byref(info),
                property_id,
                ctypes.byref(kind),
                buffer,
                len(buffer),
                ctypes.byref(length),
            ):
                continue
            if kind.value == 1 and 2 <= length.value <= len(buffer):
                return wide_string(buffer.raw[: length.value]) or "Optical drive"
        return "Optical drive"

    def _arrival(self, handle: int, info: DeviceInfoData) -> int | None:
        value = ctypes.c_uint64()
        kind, length = ctypes.c_uint32(), ctypes.c_uint32()
        if not self._dll.SetupDiGetDevicePropertyW(
            handle,
            ctypes.byref(info),
            ctypes.byref(LAST_ARRIVAL),
            ctypes.byref(kind),
            ctypes.byref(value),
            8,
            ctypes.byref(length),
            0,
        ):
            return None
        if (
            kind.value != 0x10 or length.value != 8 or value.value == 0
        ):  # DEVPROP_TYPE_FILETIME
            return None
        return value.value

    def _device(self, handle: int, interface: DeviceInterfaceData) -> WindowsDevice:
        size = ctypes.c_uint32()
        success = self._dll.SetupDiGetDeviceInterfaceDetailW(
            handle, ctypes.byref(interface), None, 0, ctypes.byref(size), None
        )
        number = last_error()
        if not success and number != 122:
            raise device_error(number, "Reading optical interface size")
        if success or not 6 <= size.value <= 65536:
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE,
                "Invalid optical interface detail size",
            )
        buffer = ctypes.create_string_buffer(size.value)
        # SDK cbSize is eight on 64-bit Windows; the UTF-16 path starts
        # at byte four, not after the padded structure's sizeof.
        ctypes.c_uint32.from_buffer(buffer).value = 8
        info = DeviceInfoData()
        info.size = ctypes.sizeof(info)
        if not self._dll.SetupDiGetDeviceInterfaceDetailW(
            handle,
            ctypes.byref(interface),
            buffer,
            len(buffer),
            ctypes.byref(size),
            ctypes.byref(info),
        ):
            raise device_error(last_error(), "Reading optical interface path")
        if not 6 <= size.value <= len(buffer):
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE,
                "Invalid optical interface path length",
            )
        path = wide_string(buffer.raw[4 : size.value])
        if not path.startswith("\\\\?\\"):
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE, "Invalid optical interface path"
            )
        instance = self._instance(handle, info)
        return WindowsDevice(
            f"windows:{instance.casefold()}",
            self._name(handle, info),
            path,
            self._arrival(handle, info),
        )

    def devices(self, cancel: CancellationToken) -> tuple[WindowsDevice, ...]:
        cancel.check()
        handle = self._dll.SetupDiGetClassDevsW(
            ctypes.byref(CDROM_INTERFACE), None, None, 0x12
        )
        if handle in (None, INVALID_HANDLE):
            raise device_error(last_error(), "Enumerating optical drives")

        devices = []
        try:
            index = 0
            while True:
                cancel.check()
                interface = DeviceInterfaceData()
                interface.size = ctypes.sizeof(interface)
                if not self._dll.SetupDiEnumDeviceInterfaces(
                    handle,
                    None,
                    ctypes.byref(CDROM_INTERFACE),
                    index,
                    ctypes.byref(interface),
                ):
                    number = last_error()
                    if number == 259:  # ERROR_NO_MORE_ITEMS
                        break
                    raise device_error(number, "Enumerating optical interfaces")
                index += 1

                try:
                    devices.append(self._device(handle, interface))
                except DeviceError as error:
                    # The SetupAPI snapshot can contain an interface that has
                    # just disappeared. It must not invalidate another drive.
                    if error.code != DeviceErrorCode.DISCONNECTED:
                        raise
            cancel.check()
            return tuple(devices)
        finally:
            self._dll.SetupDiDestroyDeviceInfoList(handle)


def discover_devices(cancel: CancellationToken) -> tuple[WindowsDevice, ...]:
    return SetupApi().devices(cancel)
