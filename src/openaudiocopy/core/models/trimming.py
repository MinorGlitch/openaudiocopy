"""Exact file-relative boundaries retained after removing whole silent sectors."""

from dataclasses import dataclass

from .units import SampleFrameCount, SampleFramePosition, SampleRange


@dataclass(frozen=True, slots=True)
class TrimResult:
    input_frames: SampleFrameCount
    leading_frames: SampleFrameCount = SampleFrameCount(0)
    trailing_frames: SampleFrameCount = SampleFrameCount(0)

    def __post_init__(self) -> None:
        if (
            any(
                type(value) is not int or value < 0
                for value in (
                    self.input_frames,
                    self.leading_frames,
                    self.trailing_frames,
                )
            )
            or self.leading_frames + self.trailing_frames > self.input_frames
        ):
            raise ValueError("Invalid trimmed PCM extent")

    @property
    def frames(self) -> SampleFrameCount:
        return SampleFrameCount(
            self.input_frames - self.leading_frames - self.trailing_frames
        )

    @property
    def retained(self) -> SampleRange:
        return SampleRange(
            SampleFramePosition(self.leading_frames),
            SampleFramePosition(self.input_frames - self.trailing_frames),
        )

    def map_range(self, original: SampleRange) -> SampleRange | None:
        start = max(original.start, self.retained.start)
        end = min(original.end, self.retained.end)
        if start >= end:
            return None
        return SampleRange(
            SampleFramePosition(start - self.leading_frames),
            SampleFramePosition(end - self.leading_frames),
        )
