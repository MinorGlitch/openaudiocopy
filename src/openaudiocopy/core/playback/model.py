"""Playback positions count stereo frames in the selected playlist."""

from dataclasses import dataclass
from enum import StrEnum

from openaudiocopy.core.models.units import SampleFramePosition, SampleRange


class PlaybackState(StrEnum):
    STOPPED = "Stopped"
    BUFFERING = "Buffering"
    PLAYING = "Playing"
    PAUSED = "Paused"
    STOPPING = "Stopping"
    FAILED = "Playback failed"


@dataclass(frozen=True, slots=True)
class Playlist:
    ranges: tuple[SampleRange, ...]
    labels: tuple[str, ...]

    def __post_init__(self) -> None:
        if not self.ranges or len(self.labels) != len(self.ranges):
            raise ValueError("Playback needs named audio ranges")
        if any(r.frames <= 0 for r in self.ranges):
            raise ValueError("Playback ranges must contain audio")

    @property
    def frames(self) -> int:
        return sum(r.frames for r in self.ranges)

    def locate(self, position: int) -> tuple[int, int]:
        position = max(0, min(position, self.frames - 1))
        for index, region in enumerate(self.ranges):
            if position < region.frames:
                return index, region.start + position
            position -= region.frames
        raise AssertionError("Playlist position escaped its range")

    def start(self, index: int) -> int:
        return sum(r.frames for r in self.ranges[:index])

    def remaining(self, position: int) -> tuple[SampleRange, ...]:
        if position >= self.frames:
            return ()
        index, address = self.locate(position)
        ranges = [SampleRange(SampleFramePosition(address), self.ranges[index].end)]
        for region in self.ranges[index + 1 :]:
            if ranges[-1].end == region.start:
                ranges[-1] = SampleRange(ranges[-1].start, region.end)
            else:
                ranges.append(region)
        return tuple(ranges)
