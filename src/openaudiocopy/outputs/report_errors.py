"""EAC's two summary inputs: an error flag and a count of stopped items.

EAC writes "No errors occurred" only when no item set its error flag and no
item was stopped. Position findings (except in Burst mode), length errors and
file write errors set the flag. A Test/Copy CRC mismatch or an AccurateRip
mismatch does not; OpenAudioCopy reports those in its own section.
"""

from openaudiocopy.core.jobs.model import JobPhase, JobResult


class ReportTally:
    def __init__(self, job: JobResult) -> None:
        self.errors = job.failure is not None
        self.stops = 0

    def error(self) -> None:
        self.errors = True

    def stop(self) -> None:
        self.stops += 1

    def finish(self, job: JobResult) -> None:
        """A run that ended before its last item counts as one stopped item."""
        if job.phase == JobPhase.CANCELLED and not self.stops:
            self.stops = 1

    def summary_line(self) -> str:
        if self.errors or self.stops:
            return "There were errors"
        return "No errors occurred"
