"""Scripted drives whose sector caches hold back, limit or time their reads."""

from dataclasses import replace

from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware.cache import SectorRead
from openaudiocopy.devices.hardware.interfaces import AudioTransfer
from support.scripted_drive import (
    AnswerRead,
    AudioRead,
    CachedBackend,
    PacketLimit,
    ReadBehaviour,
    ScriptedBackend,
)


def large_layout() -> DiscLayout:
    return DiscLayout(
        "large",
        (DiscTrack(1, SectorAddress(0), SectorAddress(300_000)),),
        SectorAddress(300_000),
    )


def span(start: int, count: int) -> SectorRead:
    return SectorRead(SectorAddress(start), SectorCount(count))


class PacketLimitedBackend(CachedBackend):
    """A FIFO cache reader that refuses commands longer than its native packet."""

    def __init__(self, maximum: int) -> None:
        super().__init__(
            capacity=8, read_ahead=2, fifo=True, commands=(PacketLimit(maximum),)
        )
        self.info = replace(self.info, max_read_sectors=SectorCount(64))


class SectorCosts(ReadBehaviour):
    """Advance a clock by the scripted cost of each sector a command returns."""

    def __init__(self, costs: list[float]) -> None:
        self.costs = costs
        self.seconds = 0.0

    def answer(
        self, backend: ScriptedBackend, read: AudioRead, inner: AnswerRead
    ) -> AudioTransfer:
        transfer = inner(read)
        self.seconds += sum(
            self.costs[sector] for sector in range(read.start, read.start + read.count)
        )
        return transfer


class RegionTimedBackend(CachedBackend):
    """A cache reader whose sectors 11 to 27 are a hundred times slower to read."""

    def __init__(self) -> None:
        costs = [0.001] * 72
        costs[11:28] = [0.1] * 17
        super().__init__(capacity=8, commands=(SectorCosts(costs),))

    @property
    def costs(self) -> list[float]:
        return self.behaviour(SectorCosts).costs

    @property
    def seconds(self) -> float:
        return self.behaviour(SectorCosts).seconds

    @seconds.setter
    def seconds(self, value: float) -> None:
        self.behaviour(SectorCosts).seconds = value

    def clock(self) -> float:
        return self.seconds
