"""CD emphasis observations and file-relative processing intervals."""

from dataclasses import dataclass
from enum import StrEnum


class Emphasis(StrEnum):
    UNKNOWN = "unknown"
    ABSENT = "absent"
    PRESENT = "present"
    CONFLICT = "conflict"
    CORRECTED = "corrected"


class EmphasisOverride(StrEnum):
    AUTO = "auto"
    PRESENT = "present"
    ABSENT = "absent"


@dataclass(frozen=True, slots=True)
class DiscEmphasis:
    toc: bool | None = False
    subchannel: Emphasis = Emphasis.UNKNOWN
    checked: bool = False
    override: EmphasisOverride = EmphasisOverride.AUTO

    def __post_init__(self) -> None:
        if self.toc is not None and type(self.toc) is not bool:
            raise ValueError("Invalid TOC pre-emphasis indication")
        if (
            not isinstance(self.subchannel, Emphasis)
            or self.subchannel == Emphasis.CORRECTED
        ):
            raise ValueError("Invalid subchannel pre-emphasis indication")
        if type(self.checked) is not bool or not isinstance(
            self.override, EmphasisOverride
        ):
            raise ValueError("Invalid pre-emphasis choice")

    @property
    def status(self) -> Emphasis:
        if self.override != EmphasisOverride.AUTO:
            return Emphasis(self.override.value)
        if self.toc is None:
            return self.subchannel
        toc = Emphasis.PRESENT if self.toc else Emphasis.ABSENT
        if self.subchannel == Emphasis.UNKNOWN:
            return toc
        if self.subchannel != toc:
            return Emphasis.CONFLICT
        return toc


@dataclass(frozen=True, slots=True)
class EmphasisRegion:
    start: int
    end: int
    status: Emphasis

    def __post_init__(self) -> None:
        if (
            type(self.start) is not int
            or type(self.end) is not int
            or self.end <= self.start
            or not isinstance(self.status, Emphasis)
        ):
            raise ValueError("Invalid pre-emphasis audio interval")


def validate_regions(regions: tuple[EmphasisRegion, ...], frames: int) -> None:
    if not isinstance(regions, tuple) or len(regions) > 4096:
        raise ValueError("Invalid pre-emphasis intervals")
    position = 0
    for region in regions:
        if not isinstance(region, EmphasisRegion) or region.start != position:
            raise ValueError("Pre-emphasis intervals must cover consecutive audio")
        position = region.end
    if regions and position != frames:
        raise ValueError("Pre-emphasis intervals differ from the audio length")


def select_regions(
    regions: tuple[EmphasisRegion, ...], start: int, end: int
) -> tuple[EmphasisRegion, ...]:
    return tuple(
        EmphasisRegion(
            max(start, region.start) - start,
            min(end, region.end) - start,
            region.status,
        )
        for region in regions
        if region.start < end and region.end > start
    )


def merge_regions(regions: tuple[EmphasisRegion, ...]) -> tuple[EmphasisRegion, ...]:
    merged: list[EmphasisRegion] = []
    for region in regions:
        if (
            merged
            and merged[-1].end == region.start
            and merged[-1].status == region.status
        ):
            previous = merged.pop()
            region = EmphasisRegion(previous.start, region.end, region.status)
        merged.append(region)
    return tuple(merged)
