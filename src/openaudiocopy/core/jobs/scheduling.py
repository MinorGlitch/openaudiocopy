"""Limits apply to read passes; scheduled rests run between device commands."""

import time
from collections.abc import Callable

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.models.read_policy import ReadPolicy

from .control import TrackReadAborted


class RecoveryTimeLimit(JobCancelled):
    """Unwind secure checkpoints through the usual cooperative cancellation path."""


class ReadingSchedule:
    def __init__(
        self,
        policy: ReadPolicy,
        notify: Callable[[str], None] | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.policy = policy
        self.clock = clock
        self.notify = notify
        self._started: float | None = None
        self._elapsed = 0.0
        self._cooled = 0.0
        self._pause_started: float | None = None
        self._pass_cooling = 0.0
        self._recovery_limit: float | None = None
        self.recovery_deadline: float | None = None

    @property
    def reading(self) -> bool:
        return self._started is not None

    @property
    def cooling_seconds(self) -> float:
        current = 0.0
        if self._pause_started is not None:
            current = self.clock() - self._pause_started
        return self._cooled + current

    def active_read_clock(self) -> float:
        """Monotonic reading time excluding deliberate drive rests."""
        return self.clock() - self.cooling_seconds

    def start_recovery(self) -> None:
        if self._recovery_limit is not None and self.recovery_deadline is None:
            self.recovery_deadline = self.active_read_clock() + self._recovery_limit

    def begin_pass(
        self, cancel: CancellationToken, frames: int, *, secure: bool = False
    ) -> CancellationToken:
        if self._started is not None:
            raise RuntimeError("A scheduled read pass is already running")
        self._started = self.clock()
        self._pass_cooling = self.cooling_seconds
        self.recovery_deadline = None
        self._recovery_limit = None
        if self.policy.duration_multiplier is None:
            if not secure:
                return cancel
            # Allow short difficult excerpts a complete trial. An unattended
            # pass on widespread damage must still return a resumable result.
            self._recovery_limit = max(120.0, min(900.0, 5 * frames / 44100))
        return _PassControl(cancel, self, frames)

    def finish_pass(self) -> None:
        if self._started is not None:
            self._elapsed += (
                self.clock()
                - self._started
                - (self.cooling_seconds - self._pass_cooling)
            )
            self._started = None

    def before_read(self, cancel: CancellationToken) -> None:
        cancel.check()
        interval = self.policy.cooling_interval_seconds
        if not interval or self._started is None:
            return
        elapsed = self._elapsed + self.clock() - self._started
        elapsed -= self.cooling_seconds - self._pass_cooling
        if elapsed < interval:
            return

        duration = self.policy.cooling_duration_seconds
        if self.notify is not None:
            self.notify(f"Cooling drive for {duration / 60:g} minutes")
        self._pause_started = self.clock()
        try:
            # PassControl discounts an ongoing rest from its deadline. Its wait
            # still checks user cancellation and Skip Track throughout the rest.
            cancel.wait(duration)
        finally:
            self._cooled += self.clock() - self._pause_started
            self._pause_started = None
            self._started = self.clock()
            self._pass_cooling = self.cooling_seconds
            self._elapsed = 0.0
        cancel.check()


class _PassControl(CancellationToken):
    def __init__(
        self, parent: CancellationToken, schedule: ReadingSchedule, frames: int
    ) -> None:
        self.parent = parent
        self.schedule = schedule
        self.started = schedule.clock()
        self.cooled_before = schedule.cooling_seconds
        self._recovery_expired = False
        multiplier = schedule.policy.duration_multiplier
        self.limit = None if multiplier is None else frames / 44100 * multiplier

    def cancel(self) -> None:
        if not self._recovery_expired:
            self.parent.cancel()

    @property
    def cancelled(self) -> bool:
        return self.parent.cancelled or self._recovery_expired

    def check(self) -> None:
        self.parent.check()
        deadline = self.schedule.recovery_deadline
        if deadline is not None and self.schedule.active_read_clock() >= deadline:
            self._recovery_expired = True
            raise RecoveryTimeLimit(
                "Automatic secure recovery reached its time limit. "
                "Resume the saved job to continue with the remaining reads."
            )
        if self.limit is None:
            return
        elapsed = self.schedule.clock() - self.started
        elapsed -= self.schedule.cooling_seconds - self.cooled_before
        if self.limit is not None and elapsed > self.limit:
            raise TrackReadAborted("Read exceeded the configured duration limit")

    def wait(self, seconds: float) -> None:
        if seconds < 0:
            raise ValueError("Wait duration must not be negative")
        end = self.schedule.clock() + seconds
        while True:
            self.check()
            remaining = end - self.schedule.clock()
            if remaining <= 0:
                return
            self.parent.wait(min(remaining, 0.05))
