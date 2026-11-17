"""Optional extraction limits and scheduled drive rests."""

import math
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ReadPolicy:
    skip_errors: bool = False
    duration_multiplier: int | None = None
    cooling_interval_seconds: float = 0.0
    cooling_duration_seconds: float = 0.0

    def __post_init__(self) -> None:
        if type(self.skip_errors) is not bool:
            raise ValueError("Skip read errors must be boolean")
        if self.duration_multiplier is not None and (
            type(self.duration_multiplier) is not int
            or not 1 <= self.duration_multiplier <= 999
        ):
            raise ValueError("Read duration multiplier must be between 1 and 999")

        for seconds in (self.cooling_interval_seconds, self.cooling_duration_seconds):
            if (
                type(seconds) not in (int, float)
                or not 0 <= seconds <= 999 * 60
                or not math.isfinite(seconds)
            ):
                raise ValueError("Invalid drive cooling duration")
        if bool(self.cooling_interval_seconds) != bool(self.cooling_duration_seconds):
            raise ValueError("Drive cooling needs both an interval and a duration")
