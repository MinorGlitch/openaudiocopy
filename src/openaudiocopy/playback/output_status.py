"""One current output reading, shared without queuing obsolete UI updates."""

import time
from dataclasses import dataclass
from threading import Lock

SAMPLE_RATE = 44100
MAX_RATE_ADJUSTMENT = SAMPLE_RATE * 0.02
CORRECTION_SECONDS = 1.0


@dataclass(frozen=True, slots=True)
class OutputStatus:
    frames: int = 0
    submitted_frames: int = 0
    buffering: bool = True
    recorded_at: float = 0.0
    display_frame: float = 0.0
    display_rate: float = SAMPLE_RATE
    levels: tuple[int, int] = (0, 0)

    def position(self, now: float) -> int:
        return int(self.interpolated_frame(now))

    def interpolated_frame(self, now: float) -> float:
        if self.buffering:
            return float(self.frames)
        elapsed = max(0.0, now - self.recorded_at)
        return min(
            self.submitted_frames, self.display_frame + elapsed * self.display_rate
        )


class LatestOutputStatus:
    def __init__(self) -> None:
        self._lock = Lock()
        self._value = OutputStatus()
        self._peaks = (0, 0)

    def update(
        self,
        frames: int,
        submitted_frames: int,
        buffering: bool,
        levels: tuple[int, int] = (0, 0),
    ) -> None:
        with self._lock:
            if buffering:
                self._peaks = (0, 0)
            else:
                self._peaks = (
                    max(self._peaks[0], levels[0]),
                    max(self._peaks[1], levels[1]),
                )
            previous = self._value
            recorded_at = time.monotonic()
            display_frame = float(frames)
            display_rate = float(SAMPLE_RATE)
            if not buffering and not previous.buffering:
                # Native counters advance in blocks, observed at uneven poll times.
                # Keep the displayed position continuous and correct its rate gently.
                # Snapping to each counter reading produces pauses and jumps at zoom.
                display_frame = previous.interpolated_frame(recorded_at)
                error = (frames - display_frame) / CORRECTION_SECONDS
                adjustment = max(-MAX_RATE_ADJUSTMENT, min(MAX_RATE_ADJUSTMENT, error))
                display_rate += adjustment

            self._value = OutputStatus(
                frames=frames,
                submitted_frames=submitted_frames,
                buffering=buffering,
                recorded_at=recorded_at,
                display_frame=display_frame,
                display_rate=display_rate,
                levels=levels,
            )

    def read(self) -> OutputStatus:
        with self._lock:
            return self._value

    def take_levels(self) -> tuple[int, int]:
        """Keep brief peaks between UI ticks without queuing old readings."""
        with self._lock:
            peaks, self._peaks = self._peaks, (0, 0)
            return peaks
