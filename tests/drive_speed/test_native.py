"""Documented command bytes through real platform adapters and hardware sessions."""

import ctypes
import struct
import sys
from types import SimpleNamespace

import pytest
from hardware.fakes import full_toc
from hardware.native_fakes import LinuxHarness, WindowsHarness

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode, SpeedSession
from openaudiocopy.core.models.drive_speed import DriveSpeed
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.linux.native import SG_IO, SgRequest
from openaudiocopy.devices.hardware.macos.backend import MacOSBackend
from openaudiocopy.devices.hardware.macos.ioctl import NativeCd, TocRequest
from openaudiocopy.devices.hardware.macos.registry import RegistryDrive
from openaudiocopy.devices.hardware.mmc_speed import decode_speed, read_speed
from openaudiocopy.devices.hardware.windows.scsi import (
    SCSI_PASS_THROUGH,
    ScsiPassThrough,
)


def capabilities(current: int = 4224, maximum: int = 8448) -> bytes:
    # Include a block descriptor and unrelated page to verify page-relative fields.
    page = bytearray(24)
    page[0:2] = b"\x2a\x16"
    page[8:10] = maximum.to_bytes(2, "big")
    page[14:16] = current.to_bytes(2, "big")
    data = bytearray(8) + bytes(8) + b"\x01\x02\0\0" + page
    data[:2] = (len(data) - 2).to_bytes(2, "big")
    data[6:8] = (8).to_bytes(2, "big")
    return bytes(data)


def assert_query(cdb: bytes, size: int) -> None:
    assert (
        cdb == bytes.fromhex("5a 08 2a 00 00 00 00") + size.to_bytes(2, "big") + b"\0"
    )


class LinuxSpeedHarness(LinuxHarness):
    def __init__(self) -> None:
        super().__init__()
        self.rate = 4224
        self.speed_requests: list[int] = []

    def ioctl(self, fd: int, code: int, argument: int | bytearray) -> int:
        if code == SG_IO:
            assert isinstance(argument, bytearray)
            request = SgRequest.from_buffer(argument)
            cdb = ctypes.string_at(request.command, request.command_length)
            if cdb[0] == 0x5A:
                assert_query(cdb, request.data_length)
                data = capabilities(self.rate)[: request.data_length]
                ctypes.memmove(request.data, data, len(data))
                request.residual = request.data_length - len(data)
                return 0
            if cdb[0] == 0xBB:
                assert request.data_length == 0
                self.rate = int.from_bytes(cdb[2:4], "big")
                assert cdb == b"\xbb\0" + cdb[2:4] + b"\xff\xff" + bytes(6)
                self.speed_requests.append(self.rate)
                return 0
        return super().ioctl(fd, code, argument)


class WindowsSpeedHarness(WindowsHarness):
    def __init__(self) -> None:
        super().__init__()
        self.rate = 4224
        self.speed_requests: list[int] = []
        self.deny_query = False

    def open_commands(self, _path: str) -> int:
        if self.deny_query:
            raise DeviceError(
                DeviceErrorCode.PERMISSION_DENIED, "Command access denied"
            )
        return 43

    def control(
        self,
        handle: int,
        command: int,
        payload: bytes,
        capacity: int,
        *,
        alignment: int = 1,
    ) -> bytes:
        if command == 0x24060:
            assert handle == 42 and capacity == 0 and len(payload) == 12
            request_type, self.rate, write_rate, rotation = struct.unpack(
                "<IHHI", payload
            )
            assert (request_type, write_rate, rotation) == (0, 65535, 0)
            self.speed_requests.append(self.rate)
            return b""
        if command == SCSI_PASS_THROUGH:
            assert handle == 43
            data = bytearray(payload)
            request = ScsiPassThrough.from_buffer(data)
            cdb = bytes(request.command[: request.command_length])
            assert_query(cdb, request.data_length)
            assert request.direction == 1 and request.data_offset % alignment == 0
            body = capabilities(self.rate)[: request.data_length]
            data[request.data_offset : request.data_offset + len(body)] = body
            request.sense_length = 0
            return bytes(data[: request.data_offset + len(body)])
        return super().control(handle, command, payload, capacity, alignment=alignment)


@pytest.mark.parametrize("factory", [LinuxSpeedHarness, WindowsSpeedHarness])
def test_native_speed_commands_reach_hardware_session(
    factory: type[LinuxSpeedHarness] | type[WindowsSpeedHarness],
) -> None:
    fixture = factory()
    token = CancellationToken()
    drive = HardwareService(fixture.backend).load(fixture.devices[0].identifier, token)
    with drive.open(drive.layout.media_id, cancel=token) as session:
        assert isinstance(session, SpeedSession)
        assert session.read_speed(token) == DriveSpeed(4224, 8448)
        session.set_read_speed(1408, token)
        assert session.read_speed(token) == DriveSpeed(1408, 8448)
        session.set_read_speed(None, token)
    assert fixture.speed_requests == [1408, 65535]


def test_windows_read_handle_can_set_when_query_handle_is_denied() -> None:
    fixture = WindowsSpeedHarness()
    fixture.deny_query = True
    token = CancellationToken()
    drive = HardwareService(fixture.backend).load(fixture.devices[0].identifier, token)
    with drive.open(drive.layout.media_id, cancel=token) as session:
        assert isinstance(session, SpeedSession)
        with pytest.raises(DeviceError) as caught:
            session.read_speed(token)
        assert caught.value.code == DeviceErrorCode.PERMISSION_DENIED
        session.set_read_speed(1408, token)
    assert fixture.speed_requests == [1408]


def test_macos_speed_forwarding_uses_native_uint16(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rate = 4224
    requests: list[int] = []
    monkeypatch.setattr(
        "openaudiocopy.devices.hardware.macos.ioctl.os",
        SimpleNamespace(close=lambda _: None),
    )

    def ioctl(_fd: int, command: int, payload: bytearray) -> None:
        nonlocal rate
        if command == 0x40026463:
            assert len(payload) == 2
            payload[:] = rate.to_bytes(2, sys.byteorder)
        elif command == 0x80026463:
            assert len(payload) == 2
            rate = int.from_bytes(payload, sys.byteorder)
            requests.append(rate)
        else:
            request = TocRequest.from_buffer(payload)
            toc = full_toc()
            ctypes.memmove(request.buffer, toc, len(toc))
            request.buffer_length = len(toc)

    registry = (RegistryDrive("macos:90", "Reader", "disk7", "200", "1.0"),)
    backend = MacOSBackend(
        lambda _: registry,
        lambda _: NativeCd(42, ioctl),
        direct_opener=None,
    )
    token = CancellationToken()
    drive = HardwareService(backend).load("macos:90", token)
    with drive.open(drive.layout.media_id, cancel=token) as session:
        assert isinstance(session, SpeedSession)
        assert session.read_speed(token) == DriveSpeed(current_kbps=4224)
        session.set_read_speed(1408, token)
        assert session.read_speed(token) == DriveSpeed(current_kbps=1408)
        session.set_read_speed(None, token)
    assert requests == [1408, 65535]


@pytest.mark.parametrize("value", [0, 65535])
def test_unknown_speed_is_not_a_numeric_rate(value: int) -> None:
    assert decode_speed(capabilities(value, value)) == DriveSpeed()


@pytest.mark.parametrize(
    "damage", ["short", "length", "descriptor", "page", "duplicate"]
)
def test_malformed_capabilities_are_rejected(damage: str) -> None:
    data = bytearray(capabilities())
    if damage == "short":
        data.pop()
    elif damage == "length":
        data[0:2] = (65535).to_bytes(2, "big")
    elif damage == "descriptor":
        data[6:8] = (200).to_bytes(2, "big")
    elif damage == "page":
        data[21] = 255
    else:
        data += data[20:]
        data[0:2] = (len(data) - 2).to_bytes(2, "big")
    with pytest.raises(DeviceError) as caught:
        decode_speed(bytes(data))
    assert caught.value.code == DeviceErrorCode.INVALID_RESPONSE


@pytest.mark.parametrize("fault", ["header", "body", "limit"])
def test_query_validates_lengths_before_using_rate(fault: str) -> None:
    calls: list[int] = []

    def command(cdb: bytes, size: int, _cancel: CancellationToken) -> bytes:
        assert_query(cdb, size)
        calls.append(size)
        data = capabilities()[:size]
        if (fault == "header" and len(calls) == 1) or (
            fault == "body" and len(calls) == 2
        ):
            return data[:-1]
        return data

    with pytest.raises(DeviceError):
        read_speed(
            command, CancellationToken(), maximum_bytes=8 if fault == "limit" else 4096
        )
    assert len(calls) == (2 if fault == "body" else 1)
