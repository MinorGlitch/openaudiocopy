"""Bounded read-behavior observations; timing never grants secure-read capabilities."""

import hashlib
import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from statistics import median

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode, ReadSession
from openaudiocopy.core.models.units import SectorCount

from .cache import CachePlanner, SectorRead, audio_regions
from .capabilities import CacheMethod, CacheRule, HardwareIdentity
from .drive import HardwareDrive


@dataclass(frozen=True, slots=True)
class ReadObservation:
    phase: str
    seconds: float
    pcm_sha256: str


@dataclass(frozen=True, slots=True)
class CacheProbeReport:
    identity: HardwareIdentity | None
    media_id: str
    target: SectorRead
    displacement: tuple[SectorRead, ...]
    observations: tuple[ReadObservation, ...]

    @property
    def agrees(self) -> bool:
        return len({item.pcm_sha256 for item in self.observations}) == 1

    @property
    def summary(self) -> str:
        repeats = [
            item.seconds * 1000 for item in self.observations if item.phase == "repeat"
        ]
        after = [
            item.seconds * 1000
            for item in self.observations
            if item.phase == "after displacement"
        ]
        agreement = "agree" if self.agrees else "differ"
        text = (
            f"Read observations {agreement}. Median repeat: {median(repeats):.1f} ms. "
        )
        if after:
            text += f"After displacement: {median(after):.1f} ms. "
        else:
            text += "No safe window was available for the displacement probe. "
        return (
            text + "These observations do not validate cache eviction "
            "or enable secure reads."
        )


def _observe(
    session: ReadSession,
    target: SectorRead,
    phase: str,
    cancel: CancellationToken,
    clock: Callable[[], float],
) -> ReadObservation:
    cancel.check()
    before = clock()
    block = session.read(target.start, target.count, cancel)
    elapsed = clock() - before
    if not math.isfinite(elapsed) or elapsed < 0:
        raise ValueError("Invalid read-observation clock")
    cancel.check()
    return ReadObservation(phase, elapsed, hashlib.sha256(block.pcm).hexdigest())


DEFAULT_PROBE_SECTORS = SectorCount(500)


def observe_cache(
    drive: HardwareDrive,
    cancel: CancellationToken,
    *,
    eviction_sectors: SectorCount = DEFAULT_PROBE_SECTORS,
    rounds: int = 3,
    clock: Callable[[], float] = time.monotonic,
) -> CacheProbeReport:
    if type(rounds) is not int or not 1 <= rounds <= 5:
        raise ValueError("Read-behavior probes require 1–5 rounds")
    regions = audio_regions(drive.layout)
    if not regions:
        raise DeviceError(
            DeviceErrorCode.UNSUPPORTED, "No audio region is available to inspect"
        )
    region = max(regions, key=lambda item: item.count)
    target = SectorRead(
        region.start, SectorCount(min(4, region.count, drive.info.max_read_sectors))
    )
    rule = CacheRule(CacheMethod.DISPLACE, eviction_sectors=eviction_sectors)
    try:
        displacement = (
            CachePlanner()
            .plan(drive.layout, target, rule, drive.info.max_read_sectors)
            .reads
        )
    except DeviceError as error:
        if error.code != DeviceErrorCode.UNSUPPORTED:
            raise
        displacement = ()

    observations = []
    with drive.open(drive.layout.media_id, cancel=cancel) as session:
        for _ in range(rounds):
            observations.append(_observe(session, target, "initial", cancel, clock))
            observations.append(_observe(session, target, "repeat", cancel, clock))
            for read in displacement:
                session.read(read.start, read.count, cancel)
            if displacement:
                observations.append(
                    _observe(session, target, "after displacement", cancel, clock)
                )
    return CacheProbeReport(
        drive.identity, drive.layout.media_id, target, displacement, tuple(observations)
    )
