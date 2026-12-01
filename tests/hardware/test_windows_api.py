"""Exercise ctypes buffer packing at the Win32 boundary with injected DLL calls."""

import ctypes
from types import SimpleNamespace
from typing import cast
from unittest.mock import Mock

import pytest
from support.windows_api import SetupFixture, u32

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.devices.hardware.windows import discovery, kernel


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
