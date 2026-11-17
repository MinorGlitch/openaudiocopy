"""Emulate the documented OS buffer boundaries, beneath the real adapters."""

import ctypes
import random
import sys
from collections.abc import Callable
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.devices.hardware.linux.backend import LinuxBackend
from openaudiocopy.devices.hardware.linux.discovery import LinuxDevice
from openaudiocopy.devices.hardware.linux.native import (
    DRIVE_STATUS,
    GET_DISK_SEQUENCE,
    SG_IO,
    TIMED_MEDIA_CHANGE,
    SgRequest,
)
from openaudiocopy.devices.hardware.linux.native import (
    NativeCd as LinuxCd,
)
from openaudiocopy.devices.hardware.windows.abi import (
    CHECK_VERIFY,
    QUERY_PROPERTY,
    RAW_READ,
    READ_TOC_EX,
    RawReadInfo,
)
from openaudiocopy.devices.hardware.windows.backend import WindowsBackend
from openaudiocopy.devices.hardware.windows.discovery import WindowsDevice
from openaudiocopy.devices.hardware.windows.native import NativeCd as WindowsCd

from .fakes import full_toc


class LinuxHarness:
    def __init__(self) -> None:
        self.devices = [
            LinuxDevice(
                "linux:fixture",
                "Fixture drive",
                "/dev/sr0",
                11,
                0,
                Path("/sys/fixture"),
            )
        ]
        self.raw = random.Random(747).randbytes(8 * 2352)
        self.sequence = 70
        self.timestamp = 100
        self.closed: list[int] = []
        self.opened: list[LinuxCd] = []
        self.commands: list[bytes] = []
        self.after_read: Callable[[], None] = lambda: None
        self.backend = LinuxBackend(self.discover, self.open)
        self.tray_commands: list[tuple[int, int]] = []

    def discover(self, cancel: CancellationToken) -> tuple[LinuxDevice, ...]:
        cancel.check()
        return tuple(self.devices)

    def open(self, device: LinuxDevice) -> LinuxCd:
        assert device in self.devices
        reader = LinuxCd(
            42, self.ioctl, self.closed.append, max_transfer_bytes=64 * 2352
        )
        self.opened.append(reader)
        return reader

    def change_media(self) -> None:
        self.timestamp += 1
        self.sequence += 1

    def ioctl(self, fd: int, code: int, argument: int | bytearray) -> int:
        assert fd == 42
        if code == DRIVE_STATUS:
            return 4
        if code in (0x5309, 0x5319, 0x5329):
            assert isinstance(argument, int)
            self.tray_commands.append((code, argument))
            return 0
        assert isinstance(argument, bytearray)
        if code == TIMED_MEDIA_CHANGE:
            argument[:8] = self.timestamp.to_bytes(8, sys.byteorder, signed=True)
        elif code == GET_DISK_SEQUENCE:
            argument[:] = self.sequence.to_bytes(8, sys.byteorder)
        else:
            assert code == SG_IO
            request = SgRequest.from_buffer(argument)
            assert request.interface_id == ord("S")
            assert request.direction == (-3 if request.data_length else -1)
            assert request.timeout == 15000
            command = ctypes.string_at(request.command, request.command_length)
            self.commands.append(command)
            if command[0] in (0x5A, 0xBB):
                # These shared fixtures have no optional read-speed support.
                sense = bytes.fromhex("72 05 20 00")
                ctypes.memmove(request.sense, sense, len(sense))
                request.sense_length = len(sense)
                request.status = 2
                return 0
            if command[0] == 0x43:
                assert command[:7] == bytes.fromhex("43 02 02 00 00 00 00")
                assert int.from_bytes(command[7:9], "big") == request.data_length
                data = full_toc()[: request.data_length]
            else:
                assert command[0:2] == b"\xbe\x04" and command[9:] in (
                    b"\x10\0\0",
                    b"\x12\0\0",
                )
                start = int.from_bytes(command[2:6], "big")
                count = int.from_bytes(command[6:9], "big")
                data = self.raw[start * 2352 : (start + count) * 2352]
                if command[9] == 0x12:
                    data = b"".join(
                        data[i * 2352 : (i + 1) * 2352] + b"\x80" + bytes(292) + b"\x01"
                        for i in range(count)
                    )
                self.after_read()
            ctypes.memmove(request.data, data, len(data))
            request.residual = request.data_length - len(data)
        return 0


class WindowsHarness:
    def __init__(self) -> None:
        self.devices = [
            WindowsDevice(
                "windows:fixture", "Fixture drive", r"\\?\cdrom#fixture", 9000
            )
        ]
        self.raw = random.Random(747).randbytes(8 * 2352)
        self.counter = 10
        descriptor = bytearray(36)
        descriptor[:4] = (36).to_bytes(4, "little")
        descriptor[8] = 5
        descriptor[28:32] = (7).to_bytes(4, "little")
        for offset, value in ((12, "Fixture"), (16, "Reader"), (20, "1.0")):
            descriptor[offset : offset + 4] = len(descriptor).to_bytes(4, "little")
            descriptor.extend(value.encode("ascii") + b"\0")
        descriptor[4:8] = len(descriptor).to_bytes(4, "little")
        self.identity_descriptor = bytes(descriptor)
        self.closed: list[int] = []
        self.opened: list[WindowsCd] = []
        self.requests: list[RawReadInfo] = []
        self.after_read: Callable[[], None] = lambda: None
        self.descriptor = b"".join(
            value.to_bytes(4, "little") for value in (32, 32, 4704, 2, 7, 0, 0, 0)
        )
        self.backend = WindowsBackend(self.discover, self.open)
        self.tray_commands: list[tuple[int, bytes]] = []

    def discover(self, cancel: CancellationToken) -> tuple[WindowsDevice, ...]:
        cancel.check()
        return tuple(self.devices)

    def open(self, device: WindowsDevice) -> WindowsCd:
        assert device in self.devices
        reader = WindowsCd(device, 42, self, self.discover)
        self.opened.append(reader)
        return reader

    def change_media(self) -> None:
        self.counter += 1

    def control(
        self,
        handle: int,
        command: int,
        payload: bytes,
        capacity: int,
        *,
        alignment: int = 1,
    ) -> bytes:
        assert handle == 42
        if command in (0x2D0940, 0x2D4808, 0x2D480C):
            assert capacity == 0
            self.tray_commands.append((command, payload))
            return b""
        if command == CHECK_VERIFY:
            assert payload == b"" and capacity == 4
            return self.counter.to_bytes(4, "little")
        if command == QUERY_PROPERTY:
            if payload == bytes(12):
                return self.identity_descriptor[:capacity]
            assert payload == b"\x01" + bytes(11)
            return self.descriptor[:capacity]
        if command == READ_TOC_EX:
            assert payload == b"\x82\0\0\0" and capacity == 4096
            return full_toc()
        if command == 0x24060:
            raise DeviceError(DeviceErrorCode.UNSUPPORTED, "Read speed is unsupported")
        assert command == RAW_READ and alignment >= 4096
        request = RawReadInfo.from_buffer_copy(payload)
        self.requests.append(request)
        assert request.track_mode in (2, 4) and request.disk_offset % 2048 == 0
        stride = 2648 if request.track_mode == 4 else 2352
        assert capacity == request.sector_count * stride
        start = request.disk_offset // 2048
        data = self.raw[start * 2352 : (start + request.sector_count) * 2352]
        if request.track_mode == 4:
            data = b"".join(
                data[i * 2352 : (i + 1) * 2352] + b"\x81\xa5\x80" + bytes(292) + b"\x01"
                for i in range(request.sector_count)
            )
        self.after_read()
        return data

    def close(self, handle: int) -> None:
        self.closed.append(handle)
