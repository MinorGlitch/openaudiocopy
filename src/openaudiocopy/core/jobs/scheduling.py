"""Limits apply to read passes; scheduled rests run between device commands."""

from collections.abc import Callable

from openaudiocopy.core.control import CancellationToken, ReadClock
from openaudiocopy.core.models.read_policy import ReadPolicy

from .control import TrackReadAborted


class ReadingSchedule:
    def __init__(
        self,
        policy: ReadPolicy,
        notify: Callable[[str], None] | None = None,
        *,
        clock: ReadClock | None = None,
    ) -> None:
        self.policy = policy
        self.clock = clock if clock is not None else ReadClock()
        self.notify = notify
        self._started: float | None = None
        self._elapsed = 0.0
        self._cooled = 0.0
        self._pause_started: float | None = None
        self._pass_cooling = 0.0

    @property
    def reading(self) -> bool:
        return self._started is not None

    @property
    def resting(self) -> bool:
        """A cooling rest is in progress; read-time limits stand still."""
        return self._pause_started is not None

    @property
    def cooling_seconds(self) -> float:
        current = 0.0
        if self._pause_started is not None:
            current = self.clock.now() - self._pause_started
        return self._cooled + current

    def begin_pass(self, cancel: CancellationToken, frames: int) -> CancellationToken:
        if self._started is not None:
            raise RuntimeError("A scheduled read pass is already running")
        self._started = self.clock.now()
        self._pass_cooling = self.cooling_seconds
        if self.policy.duration_multiplier is None:
            return cancel
        return _PassControl(cancel, self, frames)

    def finish_pass(self) -> None:
        if self._started is not None:
            self._elapsed += (
                self.clock.now()
                - self._started
                - (self.cooling_seconds - self._pass_cooling)
            )
            self._started = None

    def before_read(self, cancel: CancellationToken) -> None:
        cancel.check()
        interval = self.policy.cooling_interval_seconds
        if not interval or self._started is None:
            return
        elapsed = self._elapsed + self.clock.now() - self._started
        elapsed -= self.cooling_seconds - self._pass_cooling
        if elapsed < interval:
            return

        duration = self.policy.cooling_duration_seconds
        if self.notify is not None:
            self.notify(f"Cooling drive for {duration / 60:g} minutes")
        self._pause_started = self.clock.now()
        try:
            # PassControl discounts an ongoing rest from its deadline. Its wait
            # still checks user cancellation and Skip Track throughout the rest.
            self.clock.pause(duration, cancel)
        finally:
            self._cooled += self.clock.now() - self._pause_started
            self._pause_started = None
            self._started = self.clock.now()
            self._pass_cooling = self.cooling_seconds
            self._elapsed = 0.0
        cancel.check()


class _PassControl(CancellationToken):
    """Ends one read pass when it exceeds its duration limit."""

    def __init__(
        self, parent: CancellationToken, schedule: ReadingSchedule, frames: int
    ) -> None:
        super().__init__(parent)
        self.schedule = schedule
        self.started = schedule.clock.now()
        self.cooled_before = schedule.cooling_seconds
        multiplier = schedule.policy.duration_multiplier
        assert multiplier is not None
        self.limit = frames / 44100 * multiplier

    def cancel(self) -> None:
        # Cancelling through a pass stops the whole job, not only this pass.
        assert self.parent is not None
        self.parent.cancel()

    def check(self) -> None:
        super().check()
        if self._remaining() < 0:
            raise TrackReadAborted("Read exceeded the configured duration limit")

    def wait(self, seconds: float) -> None:
        # The limit passes with time, which wakes no waiter, so the parent's
        # wait ends no later than the limit. A cooling rest does not count
        # toward the limit, so it waits out the rest. The parent's time may
        # be simulated; the read clock measures what passed.
        if seconds < 0:
            raise ValueError("Wait duration must not be negative")
        assert self.parent is not None
        end = self.schedule.clock.now() + seconds
        while True:
            self.check()
            remaining = end - self.schedule.clock.now()
            if remaining <= 0:
                return
            if not self.schedule.resting:
                remaining = min(remaining, max(self._remaining(), 0.0) + 0.001)
            self.parent.wait(remaining)

    def _remaining(self) -> float:
        elapsed = self.schedule.clock.now() - self.started
        elapsed -= self.schedule.cooling_seconds - self.cooled_before
        return self.limit - elapsed
