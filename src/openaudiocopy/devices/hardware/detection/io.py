"""Bounded experiments use the same locked, validated hardware session as extraction."""

import time
from collections.abc import Callable
from dataclasses import dataclass

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.units import SectorAddress, SectorCount

from ..cache import CacheDirection, CachePlanner, SectorRead, audio_regions
from ..capabilities import CacheRule
from ..drive import HardwareSession
from .model import DetectionProgress


class InconclusiveDetection(Exception):
    pass


class UnreadableProbe(InconclusiveDetection):
    """A settled test read failed, so another test location may be tried."""


def _probe_candidates(region: SectorRead) -> tuple[tuple[int, ...], ...]:
    preferred = (region.start + 4, region.start + region.count // 2, region.end - 5)
    quarters = ((1, 2, 3), (1, 3), (3, 2, 1))
    zones = []
    for index, (target, parts) in enumerate(zip(preferred, quarters, strict=True)):
        start = region.start + region.count * index // 3
        end = region.start + region.count * (index + 1) // 3
        target = min(end - 1, max(start, target))
        # Sample the full zone after a failed edge read. Fixed distances can
        # leave every fallback inside one damaged final track on a long disc.
        positions = dict.fromkeys(
            (target, *(start + (end - start) * part // 4 for part in parts))
        )
        zones.append(tuple(positions))
    return tuple(zones)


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
        progress: Callable[[DetectionProgress], None] | None = None,
    ) -> None:
        self.session = session
        self.cancel = cancel
        self.maximum = maximum
        self.clock = clock
        self.started = clock()
        self.deadline = self.started + 600
        self.stage_deadline = self.deadline
        self.commands = 0
        self.sectors = 0
        self.progress = progress
        self.phase = ""
        self._last_report = self.started
        self._probe_targets: dict[bool, tuple[int, ...]] = {}

    def begin(self, phase: str, *, seconds: float = 60) -> None:
        self.phase = phase
        self.stage_deadline = min(self.deadline, self.clock() + seconds)
        self._report(force=True)

    def _report(self, *, force: bool = False) -> None:
        now = self.clock()
        if self.progress is not None and (force or now - self._last_report >= 0.25):
            self._last_report = now
            self.progress(
                DetectionProgress(self.phase, self.commands, now - self.started)
            )

    def check_budget(self, count: int = 0) -> None:
        self.cancel.check()
        if (
            self.clock() >= self.stage_deadline
            or self.commands >= 12000
            or self.sectors + count > 500000
        ):
            raise InconclusiveDetection("Detection reached its time or read budget")

    def read(self, start: int, count: int = 1, *, c2: bool = False) -> Observation:
        self.check_budget(count)
        self.commands += 1
        self.sectors += count
        try:
            block = self.session.read(
                SectorAddress(start), SectorCount(count), self.cancel, c2=c2
            )
        except DeviceError as error:
            if error.code in (DeviceErrorCode.READ_FAILED, DeviceErrorCode.TIMEOUT):
                raise UnreadableProbe(str(error)) from error
            raise
        finally:
            self._report()
        self.cancel.check()
        return Observation(block.pcm, block.c2_masks, self.session.read_seconds)

    def probe_targets(self, *, c2: bool = False) -> tuple[int, ...]:
        """Select readable locations once per read format and detection run."""
        self.check_budget()
        if c2 in self._probe_targets:
            return self._probe_targets[c2]

        region = max(audio_regions(self.session.layout), key=lambda item: item.count)
        if region.count < 3:
            raise InconclusiveDetection("Not enough audio for three test positions")

        selected = []
        for zone, candidates in enumerate(_probe_candidates(region), start=1):
            last_error = ""
            for position in candidates:
                try:
                    self.read(position, c2=c2)
                except UnreadableProbe as error:
                    last_error = str(error)
                else:
                    selected.append(position)
                    break
            else:
                raise UnreadableProbe(
                    f"No readable test position in disc zone {zone}: {last_error}"
                )

        # Retain exactly these positions through all rates and final validation.
        # A later failure must not silently substitute a different timing sample.
        self._probe_targets[c2] = tuple(selected)
        return self._probe_targets[c2]

    def independent(
        self,
        start: int,
        count: int,
        rule: CacheRule,
        *,
        c2: bool = False,
        direction: CacheDirection | None = None,
    ) -> Observation:
        self.displace(start, count, rule, direction=direction)
        return self.read(start, count, c2=c2)

    def displace(
        self,
        start: int,
        count: int,
        rule: CacheRule,
        *,
        direction: CacheDirection | None = None,
    ) -> None:
        for window in (
            CachePlanner()
            .plan(
                self.session.layout,
                SectorRead(SectorAddress(start), SectorCount(count)),
                rule,
                self.maximum,
                direction=direction,
            )
            .reads
        ):
            # Match the extraction executor: displacement always uses PCM-only
            # commands, even when the target acquisition requests C2 pointers.
            self.read(window.start, window.count)
