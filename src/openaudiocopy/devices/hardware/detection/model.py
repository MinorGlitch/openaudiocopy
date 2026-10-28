"""Detection facts and user choices remain distinct in memory and on disk."""

from dataclasses import dataclass
from enum import StrEnum

from ..capabilities import CacheMethod, CacheRule, HardwareIdentity

DETECTOR_VERSION = 1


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
class DriveDetection:
    identity: HardwareIdentity | None
    completed_at: str
    media_fingerprint: str
    cache: CacheDetection
    accurate_stream: Finding
    c2_support: Finding
    c2_reliable: Finding
    c2_cache: CacheDetection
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
