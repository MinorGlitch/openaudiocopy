"""Explicit CD addressing units; all ranges in the engine are half-open."""

from dataclasses import dataclass
from typing import NewType

SectorAddress = NewType("SectorAddress", int)
SectorCount = NewType("SectorCount", int)
SampleFramePosition = NewType("SampleFramePosition", int)
SampleFrameCount = NewType("SampleFrameCount", int)
SampleFrameOffset = NewType("SampleFrameOffset", int)
ByteCount = NewType("ByteCount", int)

SAMPLE_RATE = 44_100
CHANNELS = 2
SAMPLE_BYTES = 2
FRAME_BYTES = CHANNELS * SAMPLE_BYTES
FRAMES_PER_SECTOR = 588
SECTOR_BYTES = FRAMES_PER_SECTOR * FRAME_BYTES
SECTORS_PER_SECOND = 75


@dataclass(frozen=True, slots=True)
class SampleRange:
    """A half-open interval of disc-relative stereo sample frames."""

    start: SampleFramePosition
    end: SampleFramePosition

    def __post_init__(self) -> None:
        if (
            type(self.start) is not int
            or type(self.end) is not int
            or self.end < self.start
        ):
            raise ValueError("Sample ranges need ordered integer frame positions")

    @property
    def frames(self) -> SampleFrameCount:
        return SampleFrameCount(self.end - self.start)

    def shifted(self, offset: SampleFrameOffset) -> SampleRange:
        return SampleRange(
            SampleFramePosition(self.start + offset),
            SampleFramePosition(self.end + offset),
        )


def sector_position(address: SectorAddress) -> SampleFramePosition:
    return SampleFramePosition(address * FRAMES_PER_SECTOR)


def sector_frames(count: SectorCount) -> SampleFrameCount:
    if count < 0:
        raise ValueError("Sector count must not be negative")

    return SampleFrameCount(count * FRAMES_PER_SECTOR)


def frame_bytes(count: SampleFrameCount) -> ByteCount:
    if count < 0:
        raise ValueError("Sample-frame count must not be negative")

    return ByteCount(count * FRAME_BYTES)
