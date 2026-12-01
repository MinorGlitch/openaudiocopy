"""Drive feature records and a buffering drive for feature detection."""

from dataclasses import replace

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware.capabilities import CacheMethod, CacheRule
from openaudiocopy.devices.hardware.detection.model import (
    CacheDetection,
    DriveDetection,
    DriveRecord,
    Finding,
    Outcome,
)
from openaudiocopy.devices.hardware.interfaces import AudioTransfer
from support.scripted_drive import CachedBackend, DetectionBackend, DetectionConnection


class BufferedBackend(DetectionBackend):
    """A command buffer can retain overlapping, already cached sectors."""

    def __init__(self, prefetch: int) -> None:
        super().__init__()
        self.info = replace(self.info, max_read_sectors=SectorCount(64))
        self.prefetch = prefetch

    def connect(self, identifier: str, cancel: CancellationToken) -> BufferedConnection:
        assert identifier == self.info.identifier
        cancel.check()
        connection = BufferedConnection(self)
        self.connections.append(connection)
        return connection


class BufferedConnection(DetectionConnection):
    def __init__(self, backend: BufferedBackend) -> None:
        super().__init__(backend)
        self.buffered = backend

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
        assert not bypass_cache
        backend = self.buffered
        if start + count > 4056:
            backend.elapsed += 0.01
            raise DeviceError(DeviceErrorCode.READ_FAILED, "Unreadable disc tail")

        backend.log.append((start, count))
        cached = all(
            position in backend.cache for position in range(start, start + count)
        )
        if not cached:
            # One-sector requests do not start read-ahead. Multi-sector reads
            # retain overlapping cached samples in their new command buffer.
            following = backend.prefetch if count > 1 else 0
            previous = dict(backend.cache)
            backend.cache.clear()
            for position in range(start, min(4056, start + count + following)):
                if position in previous:
                    backend.cache[position] = previous[position]
                    continue

                backend.physical_reads[position] += 1
                data = backend.raw[position * 2352 : (position + 1) * 2352]
                if (
                    position in backend.corrupt_first
                    and backend.physical_reads[position] == 1
                ):
                    data = bytes([data[0] ^ 0x80]) + data[1:]
                backend.cache[position] = data

        backend.elapsed += 0.0003 if cached else 0.012
        data = b"".join(
            backend.cache[position] for position in range(start, start + count)
        )
        if c2:
            data = b"".join(
                data[offset : offset + 2352] + bytes(294)
                for offset in range(0, len(data), 2352)
            )
        return AudioTransfer(data, c2_pointers=c2)


def record_for(backend: CachedBackend) -> DriveRecord:
    cache = CacheDetection(
        Finding(Outcome.YES, "Fixture cache", 9),
        CacheRule(CacheMethod.DISPLACE, SectorCount(16)),
    )
    return DriveRecord(
        DriveDetection(
            backend.identity,
            "2026-10-27T00:00:00+00:00",
            "a" * 64,
            cache,
            Finding(Outcome.YES, "Fixture overlap", 18),
            Finding(Outcome.YES, "Fixture C2 payload", 3),
        )
    )
