"""Device identity and executable cache settings for the hardware read path."""

import platform
from dataclasses import dataclass, replace
from enum import StrEnum

from openaudiocopy.core.models.disc import DriveInfo
from openaudiocopy.core.models.drive_speed import validate_rate
from openaudiocopy.core.models.units import SectorCount

MAX_DISPLACEMENT_SECTORS = 8192


class CacheMethod(StrEnum):
    UNCACHED = "uncached"
    DISPLACE = "displace"


@dataclass(frozen=True, slots=True)
class HardwareIdentity:
    device_id: str
    model: str
    firmware: str
    transport: str
    environment: str

    def __post_init__(self) -> None:
        if any(
            not isinstance(value, str) or not value.strip()
            for value in (
                self.device_id,
                self.model,
                self.firmware,
                self.transport,
                self.environment,
            )
        ):
            raise ValueError(
                "Hardware identity requires complete device/read-path metadata"
            )


def native_identity(
    device_id: str, model: str, firmware: str, transport: str
) -> HardwareIdentity | None:
    if not firmware.strip():
        return None

    environment = (
        f"{platform.system()}:{platform.release()}:"
        f"{platform.version()}:{platform.machine()}"
    )
    return HardwareIdentity(
        device_id, model.strip(), firmware.strip(), transport, environment
    )


@dataclass(frozen=True, slots=True)
class CacheRule:
    """Executable cache settings, separate from how they were determined.

    DISPLACE requires a measured eviction bound. This many consecutive audio sectors
    evict earlier target data for any allowed command split. Read-ahead is an
    independently established maximum in either direction. No FIFO/LRU behavior
    is assumed by the executor.
    """

    method: CacheMethod
    eviction_sectors: SectorCount = SectorCount(0)
    read_ahead_sectors: SectorCount = SectorCount(0)
    max_read_sectors: SectorCount = SectorCount(64)
    # None is an explicit unrestricted assumption. Empty means the unchanged
    # mode only; otherwise entries are the tested numeric/automatic requests.
    tested_speeds: tuple[int | None, ...] | None = None

    def __post_init__(self) -> None:
        if self.tested_speeds is not None:
            if type(self.tested_speeds) is not tuple or len(self.tested_speeds) > 17:
                raise ValueError("Invalid cache-tested speed requests")
            if len(set(self.tested_speeds)) != len(self.tested_speeds):
                raise ValueError("Duplicate cache-tested speed request")
            for rate in self.tested_speeds:
                if rate is not None:
                    validate_rate(rate)
        if not isinstance(self.method, CacheMethod):
            raise ValueError("Unknown cache method")
        if any(
            type(value) is not int
            for value in (
                self.eviction_sectors,
                self.read_ahead_sectors,
                self.max_read_sectors,
            )
        ):
            raise ValueError("Cache bounds must be integer sectors")
        if not 1 <= self.max_read_sectors <= 64:
            raise ValueError("Configured requests must contain 1–64 sectors")
        if not 0 <= self.read_ahead_sectors <= MAX_DISPLACEMENT_SECTORS:
            raise ValueError("Read-ahead bound is out of range")
        if self.method == CacheMethod.UNCACHED:
            if self.eviction_sectors or self.read_ahead_sectors:
                raise ValueError(
                    "An uncached rule cannot include displacement or read-ahead"
                )
        elif not 1 <= self.eviction_sectors <= MAX_DISPLACEMENT_SECTORS:
            raise ValueError("Displacement must have a bounded, positive sector count")


def configured_info(info: DriveInfo, rule: CacheRule | None) -> DriveInfo:
    if rule is None:
        return info

    displacement = rule.method == CacheMethod.DISPLACE
    return replace(
        info,
        max_read_sectors=SectorCount(min(info.max_read_sectors, rule.max_read_sectors)),
        supports_fresh_reads=True,
        supports_cache_bypass=displacement,
        requires_cache_bypass=displacement,
    )
