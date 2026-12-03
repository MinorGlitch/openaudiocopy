"""Nominal drive rates and control outcomes, separate from measured throughput."""

from dataclasses import dataclass
from enum import StrEnum

from .recovery import ReadObservation

CD_RATE_KBPS = 176
MAX_RATE_KBPS = 65534


def validate_rate(value: int) -> None:
    if type(value) is not int or not 1 <= value <= MAX_RATE_KBPS:
        raise ValueError("Drive rate must be 1–65534 kB/s")


@dataclass(frozen=True, slots=True)
class DriveSpeed:
    current_kbps: int | None = None
    maximum_kbps: int | None = None

    def __post_init__(self) -> None:
        for value in (self.current_kbps, self.maximum_kbps):
            if value is not None:
                validate_rate(value)


@dataclass(frozen=True, slots=True)
class SpeedSettings:
    """Nominal request, or automatic mode; the drive may round numeric requests."""

    requested_kbps: int | None = None
    spin_up: bool = False
    reduce_speed: bool = False
    # EAC's "Current": send no speed command, and return to the drive's own
    # speed after any change.
    keep_current: bool = False

    def __post_init__(self) -> None:
        if self.requested_kbps is not None:
            validate_rate(self.requested_kbps)
        if any(
            type(value) is not bool
            for value in (self.spin_up, self.reduce_speed, self.keep_current)
        ):
            raise ValueError("Drive preparation settings must be boolean")
        if self.keep_current and self.requested_kbps is not None:
            raise ValueError("Keeping the current speed requests no rate")


class SpeedReason(StrEnum):
    SELECTED = "selected"
    DISCOVERY = "discovery"
    RECOVERY = "recovery"
    ACCELERATION = "acceleration"
    RESTORE = "restore"


class ControlStatus(StrEnum):
    ACCEPTED = "accepted"
    CONFIRMED = "confirmed"
    ROUNDED = "rounded"
    UNCONFIRMED = "unconfirmed"
    UNCHANGED = "unchanged"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True, slots=True)
class SpeedChange:
    reason: SpeedReason
    requested_kbps: int | None
    reported_kbps: int | None
    status: ControlStatus
    detail: str = ""

    @property
    def command_accepted(self) -> bool:
        """The native setter succeeded, regardless of rate quantization."""
        return self.status != ControlStatus.UNAVAILABLE


@dataclass(frozen=True, slots=True)
class SpinUpResult:
    reads: int
    seconds: float
    completed: bool
    detail: str = ""


@dataclass(frozen=True, slots=True)
class DriveControlReport:
    initial: DriveSpeed | None = None
    changes: tuple[SpeedChange, ...] = ()
    spin_up: SpinUpResult | None = None
    evaluations: tuple[SpeedEvaluation, ...] = ()
    # Rates this session confirmed and may change between while reading.
    available_rates: tuple[int, ...] = ()
    discovery_detail: str = ""
    # The drive's own rates from feature detection; None when not determined.
    selectable_rates: tuple[int, ...] | None = None


@dataclass(frozen=True, slots=True)
class SpeedRequest:
    """Command selection and expected rate are separate for automatic mode."""

    requested_kbps: int | None
    expected_kbps: int
    reason: SpeedReason
    ceiling_kbps: int
    observation: ReadObservation
    trigger: str


class ProgressEffect(StrEnum):
    IMPROVED = "progress_observed"
    UNCHANGED = "no_progress_observed"
    INSUFFICIENT = "insufficient_observations"


@dataclass(frozen=True, slots=True)
class SpeedEvaluation:
    """Observed progress after a command; not a causal or correctness claim."""

    requested_kbps: int | None
    reported_kbps: int
    reason: SpeedReason
    before: ReadObservation
    after: ReadObservation
    effect: ProgressEffect
