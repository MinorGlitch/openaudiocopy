"""Bound progress delivery without slowing audio preparation or recorder callbacks."""

import time

from openaudiocopy.core.writing.devices import Progress, WriteProgress


class ProgressThrottle:
    def __init__(self, publish: Progress) -> None:
        self.publish = publish
        self.previous: WriteProgress | None = None
        self.last_time = 0.0

    def __call__(self, value: WriteProgress) -> None:
        now = time.monotonic()
        if (
            self.previous is None
            or (self.previous.stage, self.previous.track) != (value.stage, value.track)
            or now - self.last_time >= 0.1
            or (value.total > 0 and value.completed >= value.total)
        ):
            self.previous = value
            self.last_time = now
            self.publish(value)
