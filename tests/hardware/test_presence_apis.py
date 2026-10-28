"""Native identity queries: exact ABI widths, replacement, errors and cancellation."""

import ctypes
from types import SimpleNamespace
from typing import cast
from unittest.mock import Mock

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.devices.hardware.macos import presence as mac
from openaudiocopy.devices.hardware.macos.registry import RegistryDrive
from openaudiocopy.devices.hardware.windows import presence as win
from openaudiocopy.devices.hardware.windows.abi import PropertyKey
from openaudiocopy.devices.hardware.windows.discovery import WindowsDevice


def u32(pointer: object) -> ctypes.c_uint32:
    return ctypes.cast(
        cast(ctypes.c_void_p, pointer), ctypes.POINTER(ctypes.c_uint32)
    ).contents


@pytest.mark.parametrize("failure", ["none", "drive", "media", "allocation", "cancel"])
def test_iokit_checks_active_ids_and_releases_matches(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    token = CancellationToken()
    ids = [0x112233445566, 0x223344556677]
    seen = []

    def matching(identifier: int) -> int | None:
        seen.append(identifier)
        return None if failure == "allocation" else identifier

    def lookup(port: int, identifier: int) -> int:
        assert port == 0
        if failure == "drive" and identifier == ids[0]:
            return 0
        if failure == "media" and identifier == ids[1]:
            return 0
        if failure == "cancel":
            token.cancel()
        return 91 if identifier == ids[0] else 92

    dll = SimpleNamespace(
        IORegistryEntryIDMatching=Mock(side_effect=matching),
        IOServiceGetMatchingService=Mock(side_effect=lookup),
        IOObjectRelease=Mock(return_value=0),
    )
    monkeypatch.setattr(mac.sys, "platform", "darwin")
    monkeypatch.setattr(mac.ctypes, "CDLL", lambda _: cast(ctypes.CDLL, dll))
    probe = mac.MediaPresence()
    drive = RegistryDrive(f"macos:{ids[0]}", "Reader", "disk7", str(ids[1]))
    if failure == "none":
        probe.check(drive, token)
        assert seen == ids
        assert [call.args[0] for call in dll.IOObjectRelease.call_args_list] == [91, 92]
    elif failure == "cancel":
        with pytest.raises(JobCancelled):
            probe.check(drive, token)
        dll.IOObjectRelease.assert_called_once_with(91)
    else:
        with pytest.raises(DeviceError) as caught:
            probe.check(drive, token)
        expected = {
            "drive": DeviceErrorCode.DISCONNECTED,
            "media": DeviceErrorCode.MEDIA_CHANGED,
            "allocation": DeviceErrorCode.READ_FAILED,
        }
        assert caught.value.code == expected[failure]
        assert dll.IOObjectRelease.call_count == (1 if failure == "media" else 0)
    assert dll.IORegistryEntryIDMatching.argtypes == [ctypes.c_uint64]
    assert dll.IOServiceGetMatchingService.restype is ctypes.c_uint32


@pytest.mark.parametrize(
    "failure",
    ["none", "missing", "locate", "property", "reinserted", "kind", "size", "cancel"],
)
def test_configuration_manager_checks_current_arrival(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    token = CancellationToken()
    device = WindowsDevice(
        "windows:scsi\\cdrom\\fixture",
        "Reader",
        "path",
        None if failure == "missing" else 123456789,
    )

    def locate(node: object, name: object, flags: int) -> int:
        assert flags == 0  # Present nodes only; never resurrect a removed device.
        expected = "scsi\\cdrom\\fixture\0".encode("utf-16-le")
        assert ctypes.string_at(cast(ctypes.c_void_p, name), len(expected)) == expected
        u32(node).value = 0x87654321
        return 0x0D if failure == "locate" else 0

    def property_value(
        node: int, key: object, kind: object, value: object, size: object, flags: int
    ) -> int:
        assert node == 0x87654321 and flags == 0 and u32(size).value == 8
        parsed = ctypes.cast(
            cast(ctypes.c_void_p, key), ctypes.POINTER(PropertyKey)
        ).contents
        assert parsed.pid == 102
        u32(kind).value = 0 if failure == "kind" else 0x10
        u32(size).value = 4 if failure == "size" else 8
        number = 123456790 if failure == "reinserted" else 123456789
        ctypes.cast(
            cast(ctypes.c_void_p, value), ctypes.POINTER(ctypes.c_uint64)
        ).contents.value = number
        if failure == "cancel":
            token.cancel()
        return 0x24 if failure == "property" else 0

    dll = SimpleNamespace(
        CM_Locate_DevNodeW=Mock(side_effect=locate),
        CM_Get_DevNode_PropertyW=Mock(side_effect=property_value),
    )
    monkeypatch.setattr(win, "load_library", lambda _: cast(ctypes.CDLL, dll))
    probe = win.DevicePresence()
    if failure == "none":
        probe.check(device, token)
    elif failure == "cancel":
        with pytest.raises(JobCancelled):
            probe.check(device, token)
    else:
        with pytest.raises(DeviceError) as caught:
            probe.check(device, token)
        expected = {
            "missing": DeviceErrorCode.UNSUPPORTED,
            "locate": DeviceErrorCode.DISCONNECTED,
            "property": DeviceErrorCode.DISCONNECTED,
            "reinserted": DeviceErrorCode.MEDIA_CHANGED,
            "kind": DeviceErrorCode.INVALID_RESPONSE,
            "size": DeviceErrorCode.INVALID_RESPONSE,
        }
        assert caught.value.code == expected[failure]
    assert dll.CM_Locate_DevNodeW.restype is ctypes.c_uint32
