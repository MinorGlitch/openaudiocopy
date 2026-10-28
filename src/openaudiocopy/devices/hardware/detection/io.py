"""Bounded experiments use the same locked, validated hardware session as extraction."""

import time
from collections.abc import Callable
from dataclasses import dataclass

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.units import SectorAddress, SectorCount

from ..cache import SectorRead, displacement_reads
from ..capabilities import CacheRule
from ..drive import HardwareSession


class InconclusiveDetection(Exception):
    pass


@dataclass(frozen=True, slots=True)
class Observation:
    pcm: bytes
    flags: bytes | None
    seconds: float


class Samples:
    def __init__(
        self,
        session: HardwareSession,
        cancel: CancellationToken,
        maximum: SectorCount,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.session = session
        self.cancel = cancel
        self.maximum = maximum
        self.clock = clock
        self.deadline = clock() + 180
        self.commands = 0
        self.sectors = 0

    def read(self, start: int, count: int = 1, *, c2: bool = False) -> Observation:
        self.cancel.check()
        if (
            self.clock() >= self.deadline
            or self.commands >= 12000
            or self.sectors + count > 500000
        ):
            raise InconclusiveDetection("Detection reached its time or read budget")
        self.commands += 1
        self.sectors += count
        try:
            block = self.session.read(
                SectorAddress(start), SectorCount(count), self.cancel, c2=c2
            )
        except DeviceError as error:
            if error.code in (DeviceErrorCode.READ_FAILED, DeviceErrorCode.TIMEOUT):
                raise InconclusiveDetection(str(error)) from error
            raise
        return Observation(block.pcm, block.c2_errors, self.session.read_seconds)

    def independent(
        self, start: int, count: int, rule: CacheRule, *, c2: bool = False
    ) -> Observation:
        self.displace(start, count, rule)
        return self.read(start, count, c2=c2)

    def displace(self, start: int, count: int, rule: CacheRule) -> None:
        for window in displacement_reads(
            self.session.layout,
            SectorRead(SectorAddress(start), SectorCount(count)),
            rule,
            self.maximum,
        ):
            # Match the extraction executor: displacement always uses PCM-only
            # commands, even when the target acquisition requests C2 pointers.
            self.read(window.start, window.count)
