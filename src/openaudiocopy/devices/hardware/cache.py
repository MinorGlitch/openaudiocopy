"""Plan bounded cache-displacement reads without crossing unsafe disc regions."""

from dataclasses import dataclass

from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.core.models.units import SectorAddress, SectorCount

from .capabilities import CacheMethod, CacheRule


@dataclass(frozen=True, slots=True)
class SectorRead:
    start: SectorAddress
    count: SectorCount

    @property
    def end(self) -> int:
        return self.start + self.count


def audio_regions(layout: DiscLayout) -> tuple[SectorRead, ...]:
    return tuple(
        SectorRead(start, SectorCount(end - start))
        for start, end in layout.audio_regions()
    )


def displacement_reads(
    layout: DiscLayout,
    target: SectorRead,
    rule: CacheRule,
    maximum: SectorCount,
) -> tuple[SectorRead, ...]:
    regions = audio_regions(layout)
    if (
        type(target.start) is not int
        or type(target.count) is not int
        or target.count < 1
    ):
        raise DeviceError(DeviceErrorCode.OUT_OF_RANGE, "Invalid cache target range")
    if not any(
        region.start <= target.start and target.end <= region.end for region in regions
    ):
        raise DeviceError(
            DeviceErrorCode.OUT_OF_RANGE, "Cache target is outside known audio"
        )
    if type(maximum) is not int or maximum < 1:
        raise DeviceError(DeviceErrorCode.OUT_OF_RANGE, "Invalid cache request limit")
    if rule.method == CacheMethod.UNCACHED:
        return ()

    before = target.start - rule.read_ahead_sectors
    after = target.end + rule.read_ahead_sectors
    candidates = []
    for region in regions:
        start = max(region.start, after)
        if start + rule.eviction_sectors <= region.end:
            candidates.append(start)
        end = min(region.end, before)
        if end - rule.eviction_sectors >= region.start:
            candidates.append(end - rule.eviction_sectors)
    if not candidates:
        raise DeviceError(
            DeviceErrorCode.UNSUPPORTED,
            "No safe audio window can satisfy this drive's cache-displacement rule",
        )

    # Prefer nearby windows, then forward reads for a stable tie-break. Every
    # command moves forward through one contiguous window, even when behind us.
    start = min(
        candidates, key=lambda value: (abs(value - target.start), value < target.start)
    )
    end = start + rule.eviction_sectors
    maximum = SectorCount(min(maximum, rule.max_read_sectors))
    return tuple(
        SectorRead(SectorAddress(position), SectorCount(min(maximum, end - position)))
        for position in range(start, end, maximum)
    )
