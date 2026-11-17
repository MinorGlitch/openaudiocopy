"""Column placement shared by complete views and streamed strips."""

from dataclasses import dataclass


@dataclass(frozen=True)
class OverviewLayout:
    first_frame: int
    frames: int
    first_column: int
    window_columns: int
    columns: int
    hop_frames: int

    def window_range(self, column: int) -> tuple[int, int]:
        if not 0 <= column < self.columns:
            raise IndexError("Spectral column is outside this overview")
        first = self.first_column + column * self.window_columns // self.columns
        end = self.first_column + (column + 1) * self.window_columns // self.columns
        return first, end

    def frame_range(self, column: int) -> tuple[float, float]:
        first, end = self.window_range(column)
        left = max(self.first_frame, (first - 0.5) * self.hop_frames)
        right = min(self.first_frame + self.frames, (end - 0.5) * self.hop_frames)
        if column == 0:
            left = float(self.first_frame)
        if column == self.columns - 1:
            right = float(self.first_frame + self.frames)
        return left, right


def peak_frame_range(
    first_frame: int, frames: int, columns: int, column: int
) -> tuple[int, int]:
    if not 0 <= column < columns:
        raise IndexError("Waveform column is outside this envelope")
    first = first_frame + column * frames // columns
    end = first_frame + (column + 1) * frames // columns
    return first, end
