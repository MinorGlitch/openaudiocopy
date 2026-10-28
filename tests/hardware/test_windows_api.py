"""Exercise ctypes buffer packing at the Win32 boundary with injected DLL calls."""

import ctypes
from types import SimpleNamespace
from typing import cast
from unittest.mock import Mock

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.devices.hardware.windows import discovery, kernel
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


def test_setupapi_uses_fixed_width_fields_and_utf16_detail_offset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = SetupFixture(monkeypatch)
    (device,) = discovery.SetupApi().devices(CancellationToken())
    assert device.path == fixture.path
    assert device.identifier == r"windows:scsi\cdrom\fixture"
    assert device.name == "Fixture optical drive" and device.arrival == 987654321
    fixture.dll.SetupDiDestroyDeviceInfoList.assert_called_once_with(fixture.handle)
    assert fixture.dll.SetupDiGetClassDevsW.restype is ctypes.c_void_p


@pytest.mark.parametrize("failure", ["error", "cancel"])
def test_setupapi_releases_enumeration_on_error_and_cancellation(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    fixture = SetupFixture(monkeypatch)
    token = CancellationToken()
    if failure == "error":
        fixture.detail_error = True
    else:
        fixture.cancel = token
    exception = DeviceError if failure == "error" else JobCancelled
    with pytest.raises(exception):
        discovery.SetupApi().devices(token)
    fixture.dll.SetupDiDestroyDeviceInfoList.assert_called_once_with(fixture.handle)


@pytest.mark.parametrize("returned", [4, 0, 9])
def test_kernel_receive_buffer_is_aligned_and_uses_actual_byte_count(
    monkeypatch: pytest.MonkeyPatch, returned: int
) -> None:
    handle = 0x1234567887654321

    def control(
        native_handle: int,
        command: int,
        source: object,
        source_size: int,
        destination: int,
        capacity: int,
        actual: object,
        overlapped: object,
    ) -> int:
        assert native_handle == handle and command == 123
        assert (
            source_size == 3
            and ctypes.string_at(cast(ctypes.c_void_p, source), 3) == b"abc"
        )
        assert destination % 4096 == 0 and capacity == 8 and overlapped is None
        ctypes.memmove(destination, b"data", 4)
        u32(actual).value = returned
        return 1

    dll = SimpleNamespace(
        CreateFileW=Mock(return_value=handle),
        DeviceIoControl=Mock(side_effect=control),
        CloseHandle=Mock(return_value=1),
    )
    monkeypatch.setattr(kernel, "load_library", lambda _name: cast(ctypes.CDLL, dll))
    api = kernel.KernelApi()
    assert api.open(r"\\?\fixture") == handle
    dll.CreateFileW.assert_called_once_with(
        r"\\?\fixture", 0x80000000, 3, None, 3, 0, None
    )
    assert dll.DeviceIoControl.argtypes[0] is ctypes.c_void_p
    if returned > 8:
        with pytest.raises(DeviceError) as caught:
            api.control(handle, 123, b"abc", 8, alignment=4096)
        assert caught.value.code == DeviceErrorCode.INVALID_RESPONSE
    else:
        assert api.control(handle, 123, b"abc", 8, alignment=4096) == b"data"[:returned]
    api.close(handle)
    dll.CloseHandle.assert_called_once_with(handle)
