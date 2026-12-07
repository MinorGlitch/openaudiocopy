"""Cooperative cancellation, change-driven waits and read-job time.

Engine code and device adapters share these. A waiter sleeps until something it
depends on changes or its time runs out, never on a fixed polling interval.
"""

import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from threading import Event, Lock
from types import TracebackType
from typing import Protocol


class JobCancelled(Exception):
    """A cooperative cancellation checkpoint was reached."""


class ChangeSignal:
    """Wakes the waiters registered on it when the state they watch changes."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._waiters: set[Event] = set()

    def wakes(self, event: Event) -> AbstractContextManager[None]:
        return _Registration(event, (self,))

    def add(self, event: Event) -> None:
        with self._lock:
            self._waiters.add(event)

    def discard(self, event: Event) -> None:
        with self._lock:
            self._waiters.discard(event)

    def notify(self) -> None:
        with self._lock:
            waiters = tuple(self._waiters)
        for event in waiters:
            event.set()


class _Registration:
    """Keeps one waiter's event registered on change signals while open."""

    __slots__ = ("_event", "_signals")

    def __init__(self, event: Event, signals: tuple[ChangeSignal, ...]) -> None:
        self._event = event
        self._signals = signals

    def __enter__(self) -> None:
        for signal in self._signals:
            signal.add(self._event)

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        for signal in self._signals:
            signal.discard(self._event)


class WakeSource(Protocol):
    def wakes(self, event: Event) -> AbstractContextManager[None]: ...


def wait_until(
    ready: Callable[[], bool],
    *sources: WakeSource,
    timeout: float | None = None,
) -> bool:
    """Return True once ``ready()`` is true, or False when ``timeout`` runs out.

    ``ready`` runs at the start and again only after one of ``sources`` wakes
    the waiter, so each state it reads must notify one of them. Exceptions from
    ``ready``, such as a cancellation check, propagate.
    """
    deadline = None if timeout is None else time.monotonic() + timeout
    wake = Event()
    registrations = [source.wakes(wake) for source in sources]
    for registration in registrations:
        registration.__enter__()
    try:
        while True:
            # Clearing before the check keeps a change during the check pending.
            wake.clear()
            if ready():
                return True
            if deadline is None:
                wake.wait()
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            wake.wait(remaining)
    finally:
        for registration in reversed(registrations):
            registration.__exit__(None, None, None)


class CancellationToken:
    """Cooperative cancellation. A child token also stops when its parent does."""

    def __init__(self, parent: CancellationToken | None = None) -> None:
        self.parent = parent
        self._event = Event()
        self._changed = ChangeSignal()

    def cancel(self) -> None:
        self._event.set()
        self._notify_change()

    @property
    def cancelled(self) -> bool:
        if self.parent is not None and self.parent.cancelled:
            return True
        return self._event.is_set()

    def check(self) -> None:
        if self.parent is not None:
            self.parent.check()
        if self.cancelled:
            raise JobCancelled("Cancelled by user")

    def wakes(self, event: Event) -> AbstractContextManager[None]:
        """Set ``event`` whenever ``check()`` here or in an ancestor may change."""
        signals = []
        token: CancellationToken | None = self
        while token is not None:
            signals.append(token._changed)
            token = token.parent
        return _Registration(event, tuple(signals))

    def wait(self, seconds: float) -> None:
        """Pause for device latency or a scheduled rest; stops when checks fail."""
        if seconds < 0:
            raise ValueError("Wait duration must not be negative")
        if seconds == 0:
            self.check()
            return

        def stopped() -> bool:
            self.check()
            return False

        wait_until(stopped, self, timeout=seconds)

    def _notify_change(self) -> None:
        """Wake waiters after a subclass changes what ``check()`` reports."""
        self._changed.notify()


class ReadClock:
    """Time for a read job: elapsed-time measurement and scheduled pauses.

    Read limits, cooling rests and drive spin-up all use one clock, so a test
    that substitutes it runs them in simulated time.
    """

    def __init__(self, now: Callable[[], float] = time.monotonic) -> None:
        self.now = now

    def pause(self, seconds: float, cancel: CancellationToken) -> None:
        cancel.wait(seconds)
