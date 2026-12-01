"""An extraction control whose waits advance a clock instead of sleeping."""

from openaudiocopy.core.jobs.control import ExtractionControl


class RecordedWaitsControl(ExtractionControl):
    """Record each requested wait and advance a simulated clock by it."""

    def __init__(self) -> None:
        super().__init__()
        self.now = 0.0
        self.waits: list[float] = []
        self.cancel_wait = False

    def wait(self, seconds: float) -> None:
        self.waits.append(seconds)
        self.now += seconds
        if self.cancel_wait:
            self.cancel()
        self.check()
