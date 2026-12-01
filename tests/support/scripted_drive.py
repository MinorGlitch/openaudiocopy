"""A scripted OS connection, independent of virtual-drive recovery simulation."""

import random
from collections import Counter, OrderedDict
from collections.abc import Callable
from dataclasses import replace

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.disc import DriveInfo
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware.cache import CachePlanner, SectorRead
from openaudiocopy.devices.hardware.capabilities import (
    CacheMethod,
    CacheRule,
    HardwareIdentity,
)
from openaudiocopy.devices.hardware.interfaces import (
    AudioTransfer,
    DeviceListing,
    MediaSnapshot,
)


def msf(lba: int) -> bytes:
    absolute = lba + 150
    return bytes((absolute // 4500, absolute // 75 % 60, absolute % 75))


def full_toc(
    tracks: tuple[tuple[int, int, bool], ...] = ((1, 0, False), (2, 4, False)),
    *,
    lead_out: int = 8,
) -> bytes:
    descriptors = [
        bytes.fromhex("01 10 00 a0 00 00 00 00") + bytes((tracks[0][0], 0, 0)),
        bytes.fromhex("01 10 00 a1 00 00 00 00") + bytes((tracks[-1][0], 0, 0)),
        bytes.fromhex("01 10 00 a2 00 00 00 00") + msf(lead_out),
    ]
    for number, start, data in tracks:
        descriptors.append(
            bytes((1, 0x14 if data else 0x10, 0, number, 0, 0, 0, 0)) + msf(start)
        )

    payload = b"".join(descriptors)
    return (len(payload) + 2).to_bytes(2, "big") + b"\x01\x01" + payload


class FakeBackend:
    def __init__(self) -> None:
        self.info = DriveInfo(
            "fake:optical-1",
            "Scripted optical drive",
            False,
            max_read_sectors=SectorCount(4),
            supports_c2=True,
            supports_cache_bypass=True,
            supports_fresh_reads=True,
        )
        self.snapshot = MediaSnapshot("insertion-1", full_toc())
        self.raw = random.Random(93474).randbytes(8 * 2352)
        self.connections: list[FakeConnection] = []
        self.after_read: Callable[[], None] = lambda: None
        self.transfer_override: AudioTransfer | None = None
        self.error: DeviceErrorCode | None = None
        self.reads = 0
        self.identity: HardwareIdentity | None = None

    def discover(self, cancel: CancellationToken) -> tuple[DeviceListing, ...]:
        cancel.check()
        return (DeviceListing(self.info, True),)

    def connect(self, identifier: str, cancel: CancellationToken) -> FakeConnection:
        cancel.check()
        if identifier != self.info.identifier:
            raise DeviceError(DeviceErrorCode.DISCONNECTED, "Disconnected")

        connection = FakeConnection(self)
        self.connections.append(connection)
        return connection


class FakeConnection:
    def __init__(self, backend: FakeBackend) -> None:
        self.backend = backend
        self.closed = False

    @property
    def info(self) -> DriveInfo:
        return self.backend.info

    def identity(self, cancel: CancellationToken) -> HardwareIdentity | None:
        cancel.check()
        return self.backend.identity

    def media(self, cancel: CancellationToken) -> MediaSnapshot:
        cancel.check()
        if self.backend.error:
            raise DeviceError(self.backend.error, "Scripted device error")

        return self.backend.snapshot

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
        self.backend.reads += 1
        data = self.backend.raw[start * 2352 : (start + count) * 2352]
        if c2:
            data = b"".join(
                data[i : i + 2352] + bytes(294) for i in range(0, len(data), 2352)
            )

        self.backend.after_read()
        if self.backend.transfer_override is not None:
            return self.backend.transfer_override

        return AudioTransfer(data, c2_pointers=c2, fresh=self.info.supports_fresh_reads)

    def close(self) -> None:
        assert not self.closed
        self.closed = True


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
        plain = super().read_audio(
            start, count, cancel, bypass_cache=bypass_cache, c2=False
        )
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
        if backend.shift and count == 5 and len(backend.log) % 2:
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
