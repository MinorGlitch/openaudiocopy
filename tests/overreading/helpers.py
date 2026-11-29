"""Literal independent PCM behind the production hardware session."""

import random
from collections.abc import Callable

from hardware.fakes import FakeBackend, FakeConnection

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware.interfaces import AudioTransfer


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
