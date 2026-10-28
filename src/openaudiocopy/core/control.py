"""Cooperative cancellation shared by engine and device adapters."""

from threading import Event


class JobCancelled(Exception):
    """A cooperative cancellation checkpoint was reached."""


class CancellationToken:
    def __init__(self) -> None:
        self._event = Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def check(self) -> None:
        if self.cancelled:
            raise JobCancelled("Cancelled by user")

    def wait(self, seconds: float) -> None:
        """Interruptible device latency, used by deterministic virtual sources."""
        if seconds < 0:
            raise ValueError("Wait duration must not be negative")

        if self._event.wait(seconds):
            self.check()
