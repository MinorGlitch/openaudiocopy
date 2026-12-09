"""Emulate the documented OS buffer boundaries, beneath the real adapters."""

import ctypes
import errno
import random
import sys
from collections.abc import Callable
from dataclasses import replace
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
from openaudiocopy.devices.hardware.linux.native import NativeCd as LinuxCd
from openaudiocopy.devices.hardware.macos.backend import MacOSBackend
from openaudiocopy.devices.hardware.macos.ioctl import (
    GET_SPEED,
    READ_CATALOG,
    READ_ISRC,
    READ_TOC,
    SET_SPEED,
    CatalogRequest,
    IsrcRequest,
    NativeCd,
    TocRequest,
)
from openaudiocopy.devices.hardware.macos.registry import RegistryDrive
from openaudiocopy.devices.hardware.windows.abi import (
    QUERY_PROPERTY,
    RAW_READ,
    READ_Q_CHANNEL,
    READ_TOC_EX,
    RawReadInfo,
)
from openaudiocopy.devices.hardware.windows.backend import WindowsBackend
from openaudiocopy.devices.hardware.windows.discovery import WindowsDevice
from openaudiocopy.devices.hardware.windows.native import NativeCd as WindowsCd
from support.scripted_drive import full_toc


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


# What the Windows CD-ROM class driver did in the recording
# fixtures/drives/windows-usb-dvd-rw.json. The fake answers by the real control
# codes, so a reader that sends the wrong one gets what Windows gives it.
STORAGE_CHECK_VERIFY = 0x2D4800
# Answered without the media-change count.
STORAGE_CHECK_VERIFY2 = 0x2D0800
# The transfer length reported for a full TOC, padding included.
CLASS_DRIVER_TOC_BYTES = 513


def identity_descriptor(vendor: str, product: str, revision: str) -> bytes:
    """A STORAGE_DEVICE_DESCRIPTOR for an optical drive on bus type 7 (USB)."""
    descriptor = bytearray(36)
    descriptor[:4] = (36).to_bytes(4, "little")
    descriptor[8] = 5
    descriptor[28:32] = (7).to_bytes(4, "little")
    for offset, value in ((12, vendor), (16, product), (20, revision)):
        descriptor[offset : offset + 4] = len(descriptor).to_bytes(4, "little")
        descriptor.extend(value.encode("ascii") + b"\0")
    descriptor[4:8] = len(descriptor).to_bytes(4, "little")
    return bytes(descriptor)


class WindowsHarness:
    def __init__(self) -> None:
        self.devices = [
            WindowsDevice(
                "windows:fixture", "Fixture drive", r"\\?\cdrom#fixture", 9000
            )
        ]
        self.raw = random.Random(747).randbytes(8 * 2352)
        self.counter = 10
        self.identity_descriptor = identity_descriptor("Fixture", "Reader", "1.0")
        self.c2_pointers = b"\x80" + bytes(292) + b"\x01"
        self.c2_block_error = 0x81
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
        if command == STORAGE_CHECK_VERIFY:
            assert payload == b"" and capacity == 4
            return self.counter.to_bytes(4, "little")
        if command == STORAGE_CHECK_VERIFY2:
            return b""
        if command == QUERY_PROPERTY:
            if payload == bytes(12):
                return self.identity_descriptor[:capacity]
            assert payload == b"\x01" + bytes(11)
            return self.descriptor[:capacity]
        if command == READ_TOC_EX:
            assert payload == b"\x82\0\0\0" and capacity == 4096
            return full_toc().ljust(CLASS_DRIVER_TOC_BYTES, b"\0")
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
            # MMC's C2 and block-error data: 294 pointer bytes, their OR, and a
            # pad byte that drives fill as they like.
            data = b"".join(
                data[i * 2352 : (i + 1) * 2352]
                + self.c2_pointers
                + bytes((self.c2_block_error, 0x20))
                for i in range(request.sector_count)
            )
        self.after_read()
        return data

    def close(self, handle: int) -> None:
        self.closed.append(handle)


CATALOG = "1234567890123"
ISRC = "USABC2600001"
CD_TEXT = b"\x00\x14\0\0" + bytes.fromhex("80 00 00 00") + b"Album\0" + bytes(8)


def identifier_response(track: int = 0, *, valid: bool = True) -> bytes:
    response = bytearray(24)
    # A prior playback failure must not invalidate a successful metadata command.
    response[1] = 0x14
    response[2:4] = (20).to_bytes(2, "big")
    response[4] = 3 if track else 2
    response[6] = track
    response[8] = 0x80 if valid else 0
    value = (ISRC if track else CATALOG).encode("ascii")
    response[9 : 9 + len(value)] = value
    return bytes(response)


class MetadataReplies:
    def __init__(self) -> None:
        self.text = CD_TEXT
        self.valid = True
        self.short = False
        self.text_sizes: list[int] = []
        self.identifiers: list[int] = []
        self.after_metadata: Callable[[], None] = lambda: None

    def text_data(self, capacity: int) -> bytes:
        self.text_sizes.append(capacity)
        data = self.text[:capacity]
        if self.short:
            data = data[:-1]
        self.after_metadata()
        return data

    def identifier_data(self, track: int) -> bytes:
        self.identifiers.append(track)
        data = identifier_response(track, valid=self.valid)
        if self.short:
            data = data[:-1]
        self.after_metadata()
        return data


class LinuxMetadataHarness(LinuxHarness):
    def __init__(self) -> None:
        super().__init__()
        self.metadata = MetadataReplies()

    def ioctl(self, fd: int, code: int, argument: int | bytearray) -> int:
        if code != SG_IO:
            return super().ioctl(fd, code, argument)
        assert isinstance(argument, bytearray)
        request = SgRequest.from_buffer(argument)
        command = ctypes.string_at(request.command, request.command_length)
        if command[0] == 0x42:
            track = command[6]
            expected = bytearray.fromhex("42 00 40 02 00 00 00 00 18 00")
            if track:
                expected[3], expected[6] = 3, track
            assert command == expected and request.data_length == 24
            data = self.metadata.identifier_data(track)
        elif command[:3] == b"\x43\0\x05":
            assert command[3:7] == bytes(4) and command[9] == 0
            assert int.from_bytes(command[7:9], "big") == request.data_length
            data = self.metadata.text_data(request.data_length)
        else:
            return super().ioctl(fd, code, argument)
        assert request.direction == -3
        ctypes.memmove(request.data, data, len(data))
        request.residual = request.data_length - len(data)
        return 0


class WindowsMetadataHarness(WindowsHarness):
    def __init__(self) -> None:
        super().__init__()
        self.metadata = MetadataReplies()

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
        if command == READ_Q_CHANNEL:
            assert capacity == 24 and len(payload) == 2
            assert payload[0] == (3 if payload[1] else 2)
            return self.metadata.identifier_data(payload[1])
        if command == READ_TOC_EX and payload == b"\x05\0\0\0":
            mask = int.from_bytes(self.descriptor[16:20], "little")
            assert capacity & mask == 0
            assert alignment & mask == 0
            return self.metadata.text_data(capacity)
        return super().control(handle, command, payload, capacity, alignment=alignment)


class MacOSMetadataHarness:
    def __init__(self) -> None:
        self.metadata = MetadataReplies()
        self.devices = [RegistryDrive("macos:90", "Reader", "disk7", "200", "1.0")]
        self.backend = MacOSBackend(
            lambda _cancel: tuple(self.devices),
            lambda _path: NativeCd(42, self.ioctl),
            direct_opener=None,
        )

    def change_media(self) -> None:
        current = self.devices[0]
        assert current.generation is not None
        self.devices[0] = replace(current, generation=str(int(current.generation) + 1))

    def ioctl(self, fd: int, command: int, payload: bytearray) -> None:
        assert fd == 42
        if command in (GET_SPEED, SET_SPEED):
            assert len(payload) == 2
            raise OSError(errno.ENOTTY, "Read speed is unsupported")

        if command == READ_TOC:
            request = TocRequest.from_buffer(payload)
            if request.format == 5:
                assert request.as_time == request.session == 0
                assert not any(request.reserved_first)
                assert not any(request.reserved_second)
                data = self.metadata.text_data(request.buffer_length)
            else:
                assert request.format == 2
                data = full_toc()
            ctypes.memmove(request.buffer, data, len(data))
            request.buffer_length = len(data)
            return

        assert len(payload) == 16
        if command == READ_CATALOG:
            assert bytes(payload) == bytes(16)
            self.metadata.identifier_data(0)
            if not self.metadata.valid:
                raise OSError(errno.ENOENT, "Identifier not found")
            value = CATALOG.encode() + b"\0"
            CatalogRequest.from_buffer(payload).catalog[:] = value
        else:
            assert command == READ_ISRC
            isrc_request = IsrcRequest.from_buffer(payload)
            assert not any(isrc_request.isrc) and not any(isrc_request.reserved)
            self.metadata.identifier_data(isrc_request.track)
            if not self.metadata.valid:
                raise OSError(errno.ENOENT, "Identifier not found")
            value = ISRC.encode() + b"\0"
            isrc_request.isrc[:] = value
        if self.metadata.short:
            # The BSD ioctl has fixed inline output, with no actual-length field.
            # A truncated driver write leaves the zero-initialized suffix behind.
            payload[8:13] = bytes(5)


def position_response(
    absolute: int = 900,
    relative: int = 45,
    *,
    track: int = 12,
    index: int = 1,
    status: int = 0x11,
) -> bytes:
    return (
        bytes((0, status, 0, 12, 1, 0x10, track, index))
        + absolute.to_bytes(4, "big", signed=True)
        + relative.to_bytes(4, "big", signed=True)
    )
