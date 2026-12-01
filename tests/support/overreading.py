"""Native harnesses that answer reads beyond the disc edges."""

import ctypes
import random
from collections.abc import Callable

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware.interfaces import AudioTransfer
from openaudiocopy.devices.hardware.linux.native import SG_IO, SgRequest
from openaudiocopy.devices.hardware.windows.scsi import (
    SCSI_PASS_THROUGH,
    ScsiPassThrough,
)
from support.native_harness import LinuxHarness, WindowsHarness
from support.scripted_drive import FakeBackend, FakeConnection


def audio_payload(start: int, count: int, c2: bool) -> bytes:
    return b"".join(
        (
            (sector & 0xFFFFFFFF).to_bytes(4, "little") * 588
            + (b"\x80" + bytes(293) if c2 else b"")
        )
        for sector in range(start, start + count)
    )


class LinuxEdges(LinuxHarness):
    def __init__(self) -> None:
        super().__init__()
        self.short = False

    def ioctl(self, fd: int, code: int, argument: int | bytearray) -> int:
        if code == SG_IO and isinstance(argument, bytearray):
            request = SgRequest.from_buffer(argument)
            command = ctypes.string_at(request.command, request.command_length)
            if command[0] == 0xBE:
                self.commands.append(command)
                start = int.from_bytes(command[2:6], "big", signed=True)
                count = int.from_bytes(command[6:9], "big")
                data = audio_payload(start, count, command[9] == 0x12)
                assert request.data_length == len(data)
                ctypes.memmove(request.data, data, len(data))
                request.residual = int(self.short)
                self.after_read()
                return 0
        return super().ioctl(fd, code, argument)


class WindowsEdges(WindowsHarness):
    def __init__(self) -> None:
        super().__init__()
        self.commands: list[bytes] = []
        self.short = False
        # Large enough adapter limit to test the small buffered-command bound.
        self.descriptor = b"".join(
            v.to_bytes(4, "little") for v in (32, 32, 262144, 64, 7, 0, 0, 0)
        )
        self.command_opens = 0

    def open_commands(self, path: str) -> int:
        assert path == self.devices[0].path
        self.command_opens += 1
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
        if command != SCSI_PASS_THROUGH:
            return super().control(
                handle, command, payload, capacity, alignment=alignment
            )
        assert handle == 43
        response = bytearray(payload)
        request = ScsiPassThrough.from_buffer(response)
        cdb = bytes(request.command[: request.command_length])
        self.commands.append(cdb)
        start = int.from_bytes(cdb[2:6], "big", signed=True)
        count = int.from_bytes(cdb[6:9], "big")
        audio = audio_payload(start, count, cdb[9] == 0x12)
        assert request.data_length == len(audio) <= 16384
        assert request.data_offset % alignment == 0
        assert request.direction == 1
        response[request.data_offset : request.data_offset + len(audio)] = audio
        request.sense_length = 0
        request.data_length -= int(self.short)
        self.after_read()
        return bytes(response)


class EdgeBackend(FakeBackend):
    def __init__(self, correction: int = 0) -> None:
        super().__init__()
        self.correction = correction
        self.literal = random.Random(1747).randbytes(12 * 2352)
        self.raw = self.literal[2 * 2352 : 10 * 2352]
        self.edge_error: DeviceErrorCode | None = None
        self.edge_reads: list[tuple[int, int]] = []
        # Every native transfer in order, including the one behind an edge read.
        self.transfers: list[tuple[int, int]] = []
        self.after_edge: Callable[[], None] = lambda: None
        self.available_edges = (-2, 10)
        self.corrupt_once = False

    def connect(self, identifier: str, cancel: CancellationToken) -> EdgeConnection:
        connection = EdgeConnection(self)
        self.connections.append(connection)
        return connection


class EdgeConnection(FakeConnection):
    def __init__(self, backend: EdgeBackend) -> None:
        super().__init__(backend)
        self.edge_backend = backend

    def read_audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
    ) -> AudioTransfer:
        cancel.check()
        backend = self.edge_backend
        first = (start + 2) * 588 - backend.correction
        data = backend.literal[first * 4 : (first + count * 588) * 4]
        flags = bytes(294)
        if backend.corrupt_once and (start < 0 or start + count > 8):
            data = bytes((data[0] ^ 1,)) + data[1:]
            flags = b"\x80" + bytes(293)
            backend.corrupt_once = False
        if c2:
            data = b"".join(
                data[i : i + 2352] + flags for i in range(0, len(data), 2352)
            )
        backend.reads += 1
        backend.transfers.append((start, count))
        backend.after_read()
        return AudioTransfer(data, c2_pointers=c2, fresh=True)

    def read_edge_audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
    ) -> AudioTransfer:
        self.edge_backend.edge_reads.append((start, count))
        if self.edge_backend.edge_error is not None:
            raise DeviceError(self.edge_backend.edge_error, "Scripted edge failure")
        lo, hi = self.edge_backend.available_edges
        if not lo <= start < start + count <= hi:
            raise DeviceError(DeviceErrorCode.OUT_OF_RANGE, "Outside recorded edge")
        result = self.read_audio(start, count, cancel, bypass_cache=bypass_cache, c2=c2)
        self.edge_backend.after_edge()
        return result
