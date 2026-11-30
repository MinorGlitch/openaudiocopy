"""Device identity and executable cache settings for the hardware read path."""

from dataclasses import dataclass, replace
from enum import StrEnum

from openaudiocopy.core.models.disc import DriveInfo
from openaudiocopy.core.models.units import SectorCount

MAX_DISPLACEMENT_SECTORS = 8192


class CacheMethod(StrEnum):
    UNCACHED = "uncached"
    DISPLACE = "displace"


UNKNOWN_CONNECTION = "unknown"


@dataclass(frozen=True, slots=True)
class HardwareIdentity:
    """What measured drive settings are saved under.

    It names the kind of drive and the path its audio takes, not one attached
    device: the model, its firmware, the versioned read method, and how the
    drive is connected (a bus, or the USB bridge it sits behind). The same
    drive keeps its settings after it is plugged in again, moved to another
    port or the system is updated, and two identical drives share them.
    """

    model: str
    firmware: str
    transport: str
    connection: str

    def __post_init__(self) -> None:
        if any(
            not isinstance(value, str) or not value.strip()
            for value in (
                self.model,
                self.firmware,
                self.transport,
                self.connection,
            )
        ):
            raise ValueError(
                "Hardware identity requires complete device/read-path metadata"
            )


def native_identity(
    model: str, firmware: str, transport: str, connection: str
) -> HardwareIdentity | None:
    if not firmware.strip():
        return None

    return HardwareIdentity(
        model=model.strip(),
        firmware=firmware.strip(),
        transport=transport,
        connection=connection.strip() or UNKNOWN_CONNECTION,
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

    def __post_init__(self) -> None:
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
    max_read_sectors = SectorCount(min(info.max_read_sectors, rule.max_read_sectors))

    sweep = SectorCount(0)
    if displacement:
        # Between the two reads of any command in a sweep read twice, either
        # the rest of the first reading or the start of the second must hold
        # a full eviction extent clear of that command's read-ahead. Commands
        # overlap their neighbours, hence the allowance in commands.
        sweep = SectorCount(
            2 * (rule.eviction_sectors + rule.read_ahead_sectors) + 3 * max_read_sectors
        )

    return replace(
        info,
        max_read_sectors=max_read_sectors,
        supports_fresh_reads=True,
        supports_cache_bypass=displacement,
        requires_cache_bypass=displacement,
        fresh_sweep_sectors=sweep,
    )
