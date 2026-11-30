"""Detection facts and user choices remain distinct in memory and on disk."""

import math
from dataclasses import dataclass
from enum import StrEnum

from openaudiocopy.core.models.drive_speed import validate_rate

from ..cache import CacheDirection
from ..capabilities import CacheMethod, CacheRule, HardwareIdentity

DETECTOR_VERSION = 4

# Speed probing issues at most this many commands (`MAX_PROBES`).
MAX_SELECTABLE_SPEEDS = 96

# One cache test tries at most 7 displacement extents with 4 read-ahead
# margins. Each candidate has 3 positions, 2 directions and 3 stages.
MAX_CACHE_TIMINGS = 7 * 4 * 3 * 2 * 3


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


class CacheTimingStage(StrEnum):
    CALIBRATION = "calibration"
    REPEAT = "repeat"
    RESIDENT_WINDOW = "resident_window"


@dataclass(frozen=True, slots=True)
class CacheTiming:
    """Read times one cache-test stage compared for one candidate and trial.

    Cold reads followed the candidate's displacement and had to reach the
    threshold; warm reads were the immediate repeats they were compared with.
    The resident-window stage also times the target after a reset sweep and a
    partly preloaded window, which had to be a disc read as well.
    """

    stage: CacheTimingStage
    eviction_sectors: int
    read_ahead_sectors: int
    direction: CacheDirection
    target: int
    cold_seconds: tuple[float, ...]
    warm_seconds: tuple[float, ...]
    after_reset_seconds: tuple[float, ...]
    threshold_seconds: float
    passed: bool

    def __post_init__(self) -> None:
        if not isinstance(self.stage, CacheTimingStage) or not isinstance(
            self.direction, CacheDirection
        ):
            raise ValueError("Invalid cache timing stage or direction")
        if type(self.target) is not int or any(
            type(value) is not int or value < 0
            for value in (self.eviction_sectors, self.read_ahead_sectors)
        ):
            raise ValueError("Invalid cache timing candidate")

        for values in (
            self.cold_seconds,
            self.warm_seconds,
            self.after_reset_seconds,
            (self.threshold_seconds,),
        ):
            if (
                type(values) is not tuple
                or len(values) > 3
                or any(
                    type(value) not in (int, float)
                    or not math.isfinite(value)
                    or value < 0
                    for value in values
                )
            ):
                raise ValueError("Cache timings require up to three read times")
        if type(self.passed) is not bool:
            raise ValueError("Invalid cache timing result")


@dataclass(frozen=True, slots=True)
class CacheDetection:
    caching: Finding
    rule: CacheRule | None = None
    timings: tuple[CacheTiming, ...] = ()

    def __post_init__(self) -> None:
        if (
            type(self.timings) is not tuple
            or len(self.timings) > MAX_CACHE_TIMINGS
            or any(not isinstance(timing, CacheTiming) for timing in self.timings)
        ):
            raise ValueError("Invalid cache timing records")
        if self.rule is not None:
            expected = (
                Outcome.YES if self.rule.method == CacheMethod.DISPLACE else Outcome.NO
            )
            if self.caching.outcome != expected:
                raise ValueError("Cache finding and executable rule disagree")


@dataclass(frozen=True, slots=True)
class SelectableSpeeds:
    """Read rates the drive reported back when each was requested directly.

    Probing asks for every whole multiple of the CD rate up to the rate the
    drive reports in its automatic mode. `detail` says when it ended early,
    which leaves the list incomplete.
    """

    rates: tuple[int, ...]
    detail: str = ""

    def __post_init__(self) -> None:
        if type(self.rates) is not tuple or len(self.rates) > MAX_SELECTABLE_SPEEDS:
            raise ValueError("Invalid selectable speed list")
        for rate in self.rates:
            validate_rate(rate)
        if list(self.rates) != sorted(set(self.rates)):
            raise ValueError("Selectable speeds must be distinct and ascending")
        if type(self.detail) is not str or len(self.detail) > 4096:
            raise ValueError("Invalid selectable speed detail")


@dataclass(frozen=True, slots=True)
class DriveDetection:
    identity: HardwareIdentity | None
    completed_at: str
    media_fingerprint: str
    cache: CacheDetection
    accurate_stream: Finding
    c2_support: Finding
    # None when the drive's speed could not be set or read back.
    selectable_speeds: SelectableSpeeds | None = None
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


@dataclass(frozen=True, slots=True)
class DriveOptions:
    cache: CacheChoice = CacheChoice.AUTO
    eviction_sectors: int = 500
    read_ahead_sectors: int = 0
    accurate_stream: Choice = Choice.AUTO
    # The user's choice, as in EAC: detection shows only that the drive returns
    # C2 pointers, not that they mark every error.
    use_c2: bool = False

    def __post_init__(self) -> None:
        if (
            not isinstance(self.cache, CacheChoice)
            or not isinstance(self.accurate_stream, Choice)
            or type(self.use_c2) is not bool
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
