"""Comparison coordinates count stereo sample frames in each original input."""

from dataclasses import dataclass
from enum import StrEnum

from openaudiocopy.core.models.units import SampleFramePosition, SampleRange


def region(start: int, end: int) -> SampleRange:
    return SampleRange(SampleFramePosition(start), SampleFramePosition(end))


@dataclass(frozen=True, slots=True)
class CompareOptions:
    detect_offset: bool = True
    max_offset: int = 2351
    chunk_frames: int = 8192
    max_regions: int = 1000
    anchor_frames: int = 294
    probes: int = 9

    def __post_init__(self) -> None:
        if type(self.detect_offset) is not bool:
            raise ValueError("Offset detection must be boolean")
        for name, value, low, high in (
            ("Offset limit", self.max_offset, 0, 44100),
            ("Buffer size", self.chunk_frames, 1, 65536),
            ("Region limit", self.max_regions, 1, 10000),
            ("Anchor length", self.anchor_frames, 16, 4096),
            ("Probe count", self.probes, 2, 33),
        ):
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f"{name} must be between {low} and {high}")


class DifferenceKind(StrEnum):
    DIFFERENT = "Different audio"
    FIRST_ONLY = "Only in first file"
    SECOND_ONLY = "Only in second file"


@dataclass(frozen=True, slots=True)
class Difference:
    kind: DifferenceKind
    first: SampleRange | None
    second: SampleRange | None


@dataclass(frozen=True, slots=True)
class ScanResult:
    offset: int
    first_frames: int
    second_frames: int
    compared_frames: int
    mismatched_frames: int
    first_unmatched: int
    second_unmatched: int
    regions: tuple[Difference, ...]
    region_count: int

    @property
    def identical(self) -> bool:
        return (
            self.offset == 0
            and self.mismatched_frames == 0
            and self.first_unmatched == 0
            and self.second_unmatched == 0
        )


class OffsetStatus(StrEnum):
    FOUND = "Detected"
    INCONCLUSIVE = "Inconclusive"
    DISABLED = "Not requested"


@dataclass(frozen=True, slots=True)
class OffsetAnalysis:
    status: OffsetStatus
    frames: int | None = None
    supporting_anchors: int = 0
    candidates: int = 0
    reason: str = ""
