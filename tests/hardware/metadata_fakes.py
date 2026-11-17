"""Metadata replies at each real adapter's native request boundary."""

import ctypes
import errno
from collections.abc import Callable
from dataclasses import replace

from openaudiocopy.devices.hardware.linux.native import SG_IO, SgRequest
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
from openaudiocopy.devices.hardware.windows.abi import READ_Q_CHANNEL, READ_TOC_EX

from .fakes import full_toc
from .native_fakes import LinuxHarness, WindowsHarness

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
