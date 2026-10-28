"""Measured progress for the extraction view, independent of Qt and drive APIs."""

from dataclasses import dataclass

from openaudiocopy.core.jobs.model import JobPhase, JobProgress

READING = (JobPhase.TESTING, JobPhase.READING)


def duration(seconds: float) -> str:
    minutes, second = divmod(max(0, int(seconds)), 60)
    hours, minute = divmod(minutes, 60)
    return f"{hours:d}:{minute:02d}:{second:02d}"


def audio_position(frames: int) -> str:
    seconds, sector = divmod(max(0, frames) // 588, 75)
    minute, second = divmod(seconds, 60)
    return f"{minute:02d}:{second:02d}.{sector * 100 // 75:02d}"


@dataclass(frozen=True)
class ProgressValues:
    percent: float
    elapsed: str
    remaining: str
    speed: str


def values(done: int, total: int, elapsed: float, audio: int | None) -> ProgressValues:
    percent = min(100.0, 100 * done / total) if total else 0.0
    remaining = "—"
    if total and done and elapsed > 0:
        remaining = duration(elapsed * max(0, total - done) / done)
    speed = "—"
    if audio is not None and elapsed > 0 and audio > 0:
        speed = f"{audio / 44100 / elapsed:.1f} X"
    return ProgressValues(percent, duration(elapsed), remaining, speed)


class ProgressClock:
    def __init__(self) -> None:
        self.started = 0.0
        self.stage_started = 0.0
        self.event: JobProgress | None = None
        self.audio_done = 0
        self.total_done = self.total_work = 0
        self.stage: object = None
        self.stage_stopped: float | None = None

    def start(self, now: float) -> None:
        self.started = self.stage_started = now
        self.event = None
        self.audio_done = 0
        self.total_done = self.total_work = 0
        self.stage = None
        self.stage_stopped = None

    def update(self, event: JobProgress, now: float, *, stage: object = None) -> None:
        previous = self.event
        key = stage if stage is not None else (event.phase, event.track_number)
        same_stage = previous is not None and self.stage == key
        if event.track_number is not None:
            if not same_stage:
                self.stage_started = now
            self.stage_stopped = None
            self.stage = key
        elif self.stage_stopped is None:
            self.stage_stopped = now
        if event.phase in READING:
            before = previous.track_done if same_stage and previous is not None else 0
            self.audio_done += max(0, event.track_done - before)
        # Finalization events have no track. Keep the last measured track values.
        if event.track_number is not None or self.event is None:
            self.event = event
        self.total_done, self.total_work = event.work_done, event.work_total

    def values(self, now: float) -> tuple[ProgressValues, ProgressValues]:
        event = self.event
        current = values(0, 0, 0, None)
        if event is not None:
            current = values(
                event.track_done,
                event.track_total,
                max(
                    0,
                    (self.stage_stopped if self.stage_stopped is not None else now)
                    - self.stage_started,
                ),
                event.track_done if event.phase in READING else None,
            )
        total = values(
            self.total_done,
            self.total_work,
            max(0, now - self.started),
            self.audio_done,
        )
        return current, total
