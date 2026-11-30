"""Independent sector-cache simulation beneath the hardware connection interface."""

from collections import Counter, OrderedDict
from dataclasses import replace

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware.cache import CachePlanner, SectorRead
from openaudiocopy.devices.hardware.capabilities import (
    CacheMethod,
    CacheRule,
    HardwareIdentity,
)
from openaudiocopy.devices.hardware.interfaces import AudioTransfer, MediaSnapshot

from .fakes import FakeBackend, FakeConnection, full_toc, msf


class CachedBackend(FakeBackend):
    def __init__(self, capacity: int = 3, read_ahead: int = 0) -> None:
        super().__init__()
        self.info = replace(
            self.info,
            supports_fresh_reads=False,
            supports_cache_bypass=False,
            supports_c2=False,
            max_read_sectors=SectorCount(8),
        )
        self.identity = HardwareIdentity(
            "Scripted reader", "1", "test-native-v1", "test-bus"
        )
        self.capacity = capacity
        self.read_ahead = read_ahead
        self.cache: OrderedDict[int, bytes] = OrderedDict()
        self.physical_reads: Counter[int] = Counter()
        self.log: list[tuple[int, int]] = []
        self.corrupt_first: set[int] = set()
        self.fail_at: int | None = None
        self.fail_code = DeviceErrorCode.READ_FAILED
        self.short_at: int | None = None
        # Every command that covers one of these sectors fails.
        self.unreadable: set[int] = set()
        self.raw = b"".join(
            (((0x9E3779B9 * (i + 1)) ^ 0x5A5A5A5A) & 0xFFFFFFFF).to_bytes(4, "little")
            for i in range(72 * 588)
        )
        toc = bytearray(full_toc(((1, 0, False), (2, 24, False), (3, 48, False))))
        toc[34:37] = msf(72)  # A2's binary PMIN/PSEC/PFRAME.
        self.snapshot = MediaSnapshot("insertion-1", bytes(toc))

    def cache_rule(self, *, method: CacheMethod = CacheMethod.DISPLACE) -> CacheRule:
        if method == CacheMethod.UNCACHED:
            return CacheRule(method, max_read_sectors=self.info.max_read_sectors)
        return CacheRule(
            method,
            SectorCount(self.capacity),
            SectorCount(self.read_ahead),
            self.info.max_read_sectors,
        )

    def sector(self, position: int) -> bytes:
        if position in self.cache:
            self.cache.move_to_end(position)
            return self.cache[position]
        self.physical_reads[position] += 1
        data = self.raw[position * 2352 : (position + 1) * 2352]
        if position in self.corrupt_first and self.physical_reads[position] == 1:
            data = bytes([data[0] ^ 0x80]) + data[1:]
        if self.capacity:
            self.cache[position] = data
            while len(self.cache) > self.capacity:
                self.cache.popitem(last=False)
        return data

    def connect(self, identifier: str, cancel: CancellationToken) -> FakeConnection:
        cancel.check()
        assert identifier == self.info.identifier
        connection = CachedConnection(self)
        self.connections.append(connection)
        return connection


class FifoBackend(CachedBackend):
    """Reading a resident sector does not change its eviction order."""

    def sector(self, position: int) -> bytes:
        if position in self.cache:
            return self.cache[position]
        return super().sector(position)


class CachedConnection(FakeConnection):
    def __init__(self, backend: CachedBackend) -> None:
        super().__init__(backend)
        self.source = backend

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
        assert (
            not bypass_cache and not c2
        )  # Native transport has no cache-control command.
        self.source.log.append((start, count))
        damaged = not self.source.unreadable.isdisjoint(range(start, start + count))
        if damaged or len(self.source.log) == self.source.fail_at:
            raise DeviceError(self.source.fail_code, "Scripted displacement failure")
        data = b"".join(
            self.source.sector(position) for position in range(start, start + count)
        )
        for position in range(
            start + count,
            min(len(self.source.raw) // 2352, start + count + self.source.read_ahead),
        ):
            self.source.sector(position)
        self.source.after_read()
        if len(self.source.log) == self.source.short_at:
            data = data[:-1]
        return AudioTransfer(data)


def cache_planner(
    *, readable: tuple[SectorRead, ...] = (), failed: tuple[SectorRead, ...] = ()
) -> CachePlanner:
    planner = CachePlanner()
    for window in readable:
        planner.completed(window, ())
    for read in failed:
        planner.failed(read)
    return planner
