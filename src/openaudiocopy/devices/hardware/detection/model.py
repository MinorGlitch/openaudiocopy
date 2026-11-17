"""Detection facts and user choices remain distinct in memory and on disk."""

import math
from dataclasses import dataclass
from enum import StrEnum

from ..capabilities import CacheMethod, CacheRule, HardwareIdentity

DETECTOR_VERSION = 1


@dataclass(frozen=True, slots=True)
class DetectionProgress:
    phase: str
    reads: int
    elapsed_seconds: float


class Outcome(StrEnum):
    YES = "yes"
    NO = "no"
    INCONCLUSIVE = "inconclusive"


class Choice(StrEnum):
    AUTO = "auto"
    ON = "on"
    OFF = "off"


class CacheChoice(StrEnum):
    AUTO = "auto"
    UNCACHED = "uncached"
    DISPLACE = "displace"


@dataclass(frozen=True, slots=True)
class Finding:
    outcome: Outcome
    reason: str
    observations: int = 0

    def __post_init__(self) -> None:
        if (
            not isinstance(self.outcome, Outcome)
            or not self.reason
            or len(self.reason) > 4096
        ):
            raise ValueError("Invalid detection finding")
        if (
            type(self.observations) is not int
            or not 0 <= self.observations <= 1_000_000
        ):
            raise ValueError("Invalid observation count")


def unknown(reason: str = "Not tested") -> Finding:
    return Finding(Outcome.INCONCLUSIVE, reason)


@dataclass(frozen=True, slots=True)
class CacheDetection:
    caching: Finding
    rule: CacheRule | None = None

    def __post_init__(self) -> None:
        if self.rule is not None:
            expected = (
                Outcome.YES if self.rule.method == CacheMethod.DISPLACE else Outcome.NO
            )
            if self.caching.outcome != expected:
                raise ValueError("Cache finding and executable rule disagree")


@dataclass(frozen=True, slots=True)
class ReadFormatTimings:
    pcm_single: tuple[float, ...]
    c2_single: tuple[float, ...]
    pcm_grouped: tuple[float, ...]
    c2_grouped: tuple[float, ...]
    packet_sectors: int
    group_packets: int
    speed: int | None

    def __post_init__(self) -> None:
        for values in (
            self.pcm_single,
            self.c2_single,
            self.pcm_grouped,
            self.c2_grouped,
        ):
            if len(values) != 3 or any(
                type(value) not in (int, float)
                or not math.isfinite(value)
                or value <= 0
                for value in values
            ):
                raise ValueError("Read timings require three positive measurements")
        if (
            type(self.packet_sectors) is not int
            or not 1 <= self.packet_sectors <= 64
            or type(self.group_packets) is not int
            or not 1 <= self.group_packets <= 8
            or self.speed is not None
            and (type(self.speed) is not int or self.speed <= 0)
        ):
            raise ValueError("Invalid read timing geometry or speed")

    @property
    def pcm_faster(self) -> bool:
        return all(
            pcm < c2
            for pcm, c2 in zip(
                (*self.pcm_single, *self.pcm_grouped),
                (*self.c2_single, *self.c2_grouped),
                strict=True,
            )
        )


@dataclass(frozen=True, slots=True)
class DriveDetection:
    identity: HardwareIdentity | None
    completed_at: str
    media_fingerprint: str
    cache: CacheDetection
    accurate_stream: Finding
    c2_support: Finding
    c2_reliable: Finding
    c2_cache: CacheDetection
    read_timings: ReadFormatTimings | None = None
    version: int = DETECTOR_VERSION

    def __post_init__(self) -> None:
        if self.version != DETECTOR_VERSION:
            raise ValueError("Unsupported drive detector version; run detection again")
        if len(self.completed_at) > 64 or not self.completed_at:
            raise ValueError("Invalid detection date")
        if len(self.media_fingerprint) != 64 or any(
            c not in "0123456789abcdef" for c in self.media_fingerprint
        ):
            raise ValueError("Invalid detection media fingerprint")
        if (
            self.c2_reliable.outcome == Outcome.YES
            and self.c2_support.outcome != Outcome.YES
        ):
            raise ValueError("C2 reliability requires working C2 reads")
        if self.read_timings is not None and (
            self.c2_support.outcome != Outcome.YES
            or any(
                cache.rule is None
                or self.read_timings.speed not in (cache.rule.tested_speeds or ())
                for cache in (self.cache, self.c2_cache)
            )
        ):
            raise ValueError("Read timings require both formats at a validated speed")


@dataclass(frozen=True, slots=True)
class DriveOptions:
    cache: CacheChoice = CacheChoice.AUTO
    eviction_sectors: int = 500
    read_ahead_sectors: int = 0
    accurate_stream: Choice = Choice.AUTO
    c2: Choice = Choice.AUTO

    def __post_init__(self) -> None:
        if not isinstance(self.cache, CacheChoice) or any(
            not isinstance(value, Choice) for value in (self.accurate_stream, self.c2)
        ):
            raise ValueError("Invalid drive setting")
        if any(
            type(value) is not int
            for value in (self.eviction_sectors, self.read_ahead_sectors)
        ):
            raise ValueError("Cache settings require integer sector counts")
        if (
            not 1 <= self.eviction_sectors <= 8192
            or not 0 <= self.read_ahead_sectors <= 8192
        ):
            raise ValueError("Cache settings exceed the supported bounds")


@dataclass(frozen=True, slots=True)
class DriveRecord:
    detection: DriveDetection
    options: DriveOptions = DriveOptions()
