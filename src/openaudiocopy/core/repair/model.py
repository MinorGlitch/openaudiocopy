"""Immutable ownership and coverage of temporary audio available for repair."""

from dataclasses import dataclass
from pathlib import Path

from openaudiocopy.core.models.units import SampleRange


@dataclass(frozen=True, slots=True)
class RepairAudio:
    path: Path
    extent: SampleRange
    sha256: str
    missing_ranges: tuple[SampleRange, ...] = ()

    def __post_init__(self) -> None:
        if not self.path.is_absolute() or self.extent.frames <= 0:
            raise ValueError("Repair source needs an absolute path and nonempty extent")
        if len(self.sha256) != 64 or any(
            c not in "0123456789abcdef" for c in self.sha256
        ):
            raise ValueError("Repair source needs its original SHA-256")
        previous_end = self.extent.start
        for interval in self.missing_ranges:
            if (
                interval.start < previous_end
                or interval.end > self.extent.end
                or interval.frames <= 0
            ):
                raise ValueError("Invalid repair-source missing ranges")
            previous_end = interval.end
