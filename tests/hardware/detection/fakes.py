"""Deterministic physical reads, cached returns and C2 faults beneath the session."""

from collections import OrderedDict
from dataclasses import replace

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware.interfaces import AudioTransfer

from ..cache_fakes import CachedBackend, CachedConnection
from ..fakes import full_toc, msf


class DetectionBackend(CachedBackend):
    def __init__(self, *, capacity: int = 3, read_ahead: int = 0) -> None:
        super().__init__(capacity, read_ahead)
        self.elapsed = 0.0
        self.c2_supported = True
        self.c2_fault = "clean"
        self.shift = False
        self.slow_cache = False
        self.command_seconds = 0.0
        self.inner_seek_seconds = 0.012
        self.outer_seek_seconds = 0.012
        self.separate_c2_cache = False
        self.c2_cache: OrderedDict[int, bytes] = OrderedDict()
        self.raw = b"".join(
            ((i * 0x9E3779B9) & 0xFFFFFFFF).to_bytes(4, "little")
            for i in range(4096 * 588)
        )
        toc = bytearray(full_toc(((1, 0, False),)))
        toc[34:37] = msf(4096)
        self.snapshot = replace(self.snapshot, toc=bytes(toc))

    def clock(self) -> float:
        return self.elapsed

    def connect(self, identifier: str, cancel: CancellationToken) -> CachedConnection:
        assert identifier == self.info.identifier
        cancel.check()
        connection = DetectionConnection(self)
        self.connections.append(connection)
        return connection


class DetectionConnection(CachedConnection):
    def __init__(self, backend: DetectionBackend) -> None:
        super().__init__(backend)
        self.detection_backend = backend

    def read_audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
    ) -> AudioTransfer:
        backend = self.detection_backend
        if c2 and not backend.c2_supported:
            raise DeviceError(DeviceErrorCode.UNSUPPORTED, "Fixture rejects C2")
        misses = [
            backend.physical_reads[position] for position in range(start, start + count)
        ]
        plain_cache = backend.cache
        if c2 and backend.separate_c2_cache:
            backend.cache = backend.c2_cache
        try:
            plain = super().read_audio(
                start, count, cancel, bypass_cache=bypass_cache, c2=False
            )
        finally:
            backend.cache = plain_cache
        fresh = any(
            backend.physical_reads[position] > before
            for position, before in zip(
                range(start, start + count), misses, strict=True
            )
        )
        seek = (
            backend.inner_seek_seconds if start < 2048 else backend.outer_seek_seconds
        )
        backend.elapsed += backend.command_seconds
        backend.elapsed += seek if fresh or backend.slow_cache else 0.0003
        pcm = bytearray(plain.data)
        if backend.shift and count == 4 and len(backend.log) % 2:
            offset = start * 2352 + 4
            pcm[:] = backend.raw[offset : offset + count * 2352]
        if not c2:
            return AudioTransfer(bytes(pcm))
        flags = bytearray(count * 294)
        if backend.c2_fault != "clean" and count == 4:
            # An observed error not used to construct the plain-read reference.
            pcm[400] ^= 0xFF
            if backend.c2_fault == "reliable":
                flags[50] = 0x80
            elif backend.c2_fault == "all":
                flags[:] = b"\xff" * len(flags)
        data = b"".join(
            pcm[index * 2352 : (index + 1) * 2352]
            + flags[index * 294 : (index + 1) * 294]
            for index in range(count)
        )
        return AudioTransfer(data, c2_pointers=True)
