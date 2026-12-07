"""Run an extraction through the durable application lifecycle."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager

from openaudiocopy.application.extraction_records import ExtractionRecords
from openaudiocopy.application.extraction_tasks.service import ExtractionTasks
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import AudioDrive
from openaudiocopy.core.jobs.model import JobResult
from openaudiocopy.core.jobs.progress import ProgressSink
from openaudiocopy.core.planning.plan import ExtractionPlan
from openaudiocopy.core.verification.ctdb.submission import CTDBSubmitter
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.resources import FetchMode


@contextmanager
def extraction_service(
    plan: ExtractionPlan,
    tasks: ExtractionTasks | None = None,
) -> Iterator[ExtractionTasks]:
    """Borrow the workspace catalog or open the destination's private catalog."""
    if tasks is not None:
        yield tasks
        return
    owned = ExtractionTasks(plan.destination / ".oac-extractions")
    try:
        yield owned
    finally:
        owned.close()


def extract(
    plan: ExtractionPlan,
    drive: AudioDrive,
    cancel: CancellationToken,
    progress: ProgressSink,
    provider: AccurateRipProvider | None,
    mode: FetchMode,
    records: ExtractionRecords | None = None,
    ctdb_provider: CTDBProvider | None = None,
    *,
    prepared: Callable[[ExtractionPlan], None] | None = None,
    ctdb_submitter: CTDBSubmitter | None = None,
) -> JobResult:
    with extraction_service(plan) as tasks:
        return tasks.start(
            plan,
            drive,
            cancel,
            progress,
            provider,
            mode,
            ctdb_provider,
            records,
            prepared=prepared,
            ctdb_submitter=ctdb_submitter,
        )
