"""Scripted Windows device setup API calls."""

import ctypes
from types import SimpleNamespace
from typing import cast
from unittest.mock import Mock

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.devices.hardware.windows import discovery
from openaudiocopy.devices.hardware.windows.abi import (
    DeviceInfoData,
    DeviceInterfaceData,
    PropertyKey,
)


def u32(pointer: object) -> ctypes.c_uint32:
    return ctypes.cast(
        cast(ctypes.c_void_p, pointer), ctypes.POINTER(ctypes.c_uint32)
    ).contents


class SetupFixture:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.error = 0
        self.detail_error = False
        self.cancel: CancellationToken | None = None
        self.path = r"\\?\cdrom#no-drive-letter"
        self.handle = 0x1234567887654321
        self.dll = SimpleNamespace(
            SetupDiGetClassDevsW=Mock(return_value=self.handle),
            SetupDiEnumDeviceInterfaces=Mock(side_effect=self.enumerate),
            SetupDiGetDeviceInterfaceDetailW=Mock(side_effect=self.detail),
            SetupDiGetDeviceInstanceIdW=Mock(side_effect=self.instance),
            SetupDiGetDeviceRegistryPropertyW=Mock(side_effect=self.name),
            SetupDiGetDevicePropertyW=Mock(side_effect=self.arrival),
            SetupDiDestroyDeviceInfoList=Mock(return_value=1),
        )
        monkeypatch.setattr(
            discovery, "load_library", lambda _name: cast(ctypes.CDLL, self.dll)
        )
        monkeypatch.setattr(discovery, "last_error", lambda: self.error)

    def enumerate(
        self, handle: int, _info: object, _guid: object, index: int, interface: object
    ) -> int:
        assert handle == self.handle
        assert u32(interface).value == ctypes.sizeof(DeviceInterfaceData)
        if index == 0:
            return 1
        self.error = 259
        return 0

    def detail(
        self,
        _handle: int,
        _interface: object,
        buffer: object,
        size: int,
        required: object,
        info: object,
    ) -> int:
        data = (self.path + "\0").encode("utf-16-le")
        u32(required).value = 4 + len(data)
        if size == 0:
            self.error = 122
            return 0
        assert u32(buffer).value == 8 and u32(info).value == ctypes.sizeof(
            DeviceInfoData
        )
        if self.detail_error:
            self.error = 5
            return 0
        address = ctypes.cast(cast(ctypes.c_void_p, buffer), ctypes.c_void_p).value
        assert address is not None
        ctypes.memmove(address + 4, data, len(data))
        return 1

    def instance(
        self, _handle: int, _info: object, buffer: object, size: int, required: object
    ) -> int:
        data = "SCSI\\CDROM\\Fixture\0".encode("utf-16-le")
        assert size * 2 >= len(data)
        u32(required).value = len(data) // 2
        ctypes.memmove(cast(ctypes.c_void_p, buffer), data, len(data))
        return 1

    def name(
        self,
        _handle: int,
        _info: object,
        property_id: int,
        kind: object,
        buffer: object,
        _size: int,
        required: object,
    ) -> int:
        if property_id == 12:
            return 0
        data = "Fixture optical drive\0".encode("utf-16-le")
        u32(kind).value = 1
        u32(required).value = len(data)
        ctypes.memmove(cast(ctypes.c_void_p, buffer), data, len(data))
        return 1

    def arrival(
        self,
        _handle: int,
        _info: object,
        key: object,
        kind: object,
        buffer: object,
        size: int,
        required: object,
        flags: int,
    ) -> int:
        property_key = ctypes.cast(
            cast(ctypes.c_void_p, key), ctypes.POINTER(PropertyKey)
        ).contents
        assert property_key.pid == 102 and size == 8 and flags == 0
        u32(kind).value = 0x10
        u32(required).value = 8
        ctypes.memmove(
            cast(ctypes.c_void_p, buffer), (987654321).to_bytes(8, "little"), 8
        )
        if self.cancel is not None:
            self.cancel.cancel()
        return 1
