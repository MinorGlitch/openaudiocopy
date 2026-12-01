"""Scripted drives whose sector caches hold back, limit or time their reads."""

from dataclasses import replace

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware.cache import SectorRead
from openaudiocopy.devices.hardware.interfaces import AudioTransfer
from support.scripted_drive import CachedBackend, CachedConnection


def large_layout() -> DiscLayout:
    return DiscLayout(
        "large",
        (DiscTrack(1, SectorAddress(0), SectorAddress(300_000)),),
        SectorAddress(300_000),
    )


class PacketLimitedBackend(CachedBackend):
    def __init__(self, maximum: int) -> None:
        super().__init__(capacity=8, read_ahead=2)
        self.info = replace(self.info, max_read_sectors=SectorCount(64))
        self.maximum = maximum

    def sector(self, position: int) -> bytes:
        # FIFO hits leave insertion order unchanged.
        if position in self.cache:
            return self.cache[position]
        return super().sector(position)

    def connect(self, identifier: str, cancel: CancellationToken) -> PacketConnection:
        assert identifier == self.info.identifier
        cancel.check()
        connection = PacketConnection(self)
        self.connections.append(connection)
        return connection


class PacketConnection(CachedConnection):
    def __init__(self, backend: PacketLimitedBackend) -> None:
        super().__init__(backend)
        self.limited = backend

    def read_audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
    ) -> AudioTransfer:
        if count > self.limited.maximum:
            self.limited.log.append((start, count))
            raise DeviceError(DeviceErrorCode.READ_FAILED, "Native packet is too large")
        return super().read_audio(
            start, count, cancel, bypass_cache=bypass_cache, c2=c2
        )


def span(start: int, count: int) -> SectorRead:
    return SectorRead(SectorAddress(start), SectorCount(count))


class RegionTimedConnection(CachedConnection):
    def read_audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
    ) -> AudioTransfer:
        transfer = super().read_audio(
            start, count, cancel, bypass_cache=bypass_cache, c2=c2
        )
        assert isinstance(self.source, RegionTimedBackend)
        self.source.seconds += sum(
            self.source.costs[sector] for sector in range(start, start + count)
        )
        return transfer


class RegionTimedBackend(CachedBackend):
    def __init__(self) -> None:
        super().__init__(capacity=8)
        self.seconds = 0.0
        self.costs = [0.001] * 72
        self.costs[11:28] = [0.1] * 17

    def clock(self) -> float:
        return self.seconds

    def connect(
        self, identifier: str, cancel: CancellationToken
    ) -> RegionTimedConnection:
        cancel.check()
        assert identifier == self.info.identifier
        connection = RegionTimedConnection(self)
        self.connections.append(connection)
        return connection
