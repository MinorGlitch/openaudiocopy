"""A bounded skip request interrupts one read pass without cancelling the job."""

import time
from collections.abc import Iterator
from contextlib import contextmanager
from threading import Lock

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.operation import ReadPass


class TrackSkipped(Exception):
    """The user stopped the current track pass."""


class TrackReadAborted(TrackSkipped):
    """A selected read limit or error policy stopped the current output batch."""


class TrackReadFailed(Exception):
    """A read error ended one output batch; the extraction goes on with the next.

    The failed pass records what EAC reports in the track's block: missing or
    too many samples, or the position of a timing problem.
    """


class ExtractionControl(CancellationToken):
    def __init__(self) -> None:
        super().__init__()
        self._lock = Lock()
        self._reading: tuple[int, ReadPass] | None = None
        self._skip = False

    def skip_track(self, expected: tuple[int, ReadPass] | None = None) -> bool:
        with self._lock:
            if self._reading is None or (
                expected is not None and self._reading != expected
            ):
                return False
            self._skip = True
            return True

    @contextmanager
    def track_pass(self, number: int, kind: ReadPass) -> Iterator[None]:
        with self._lock:
            self._reading, self._skip = (number, kind), False
        try:
            yield
            super().check()
            with self._lock:
                if self._skip:
                    raise TrackSkipped("Skipped by user")
                # Stop accepting skip requests atomically with the final check.
                self._reading = None
        finally:
            with self._lock:
                self._reading, self._skip = None, False

    def check(self) -> None:
        super().check()
        with self._lock:
            if self._reading and self._skip:
                raise TrackSkipped("Skipped by user")

    def wait(self, seconds: float) -> None:
        if seconds < 0:
            raise ValueError("Wait duration must not be negative")
        end = time.monotonic() + seconds
        while True:
            self.check()
            remaining = end - time.monotonic()
            if remaining <= 0:
                return
            super().wait(min(remaining, 0.05))
