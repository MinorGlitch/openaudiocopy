"""The one way tests run an extraction: through the application task catalog."""

from collections.abc import Callable
from contextlib import ExitStack
from unittest.mock import patch

from openaudiocopy.application.extraction import extract
from openaudiocopy.application.extraction_records import ExtractionRecords
from openaudiocopy.application.extraction_tasks.preparation import (
    VerificationPreparation,
)
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import AudioDrive
from openaudiocopy.core.jobs.model import JobResult
from openaudiocopy.core.jobs.progress import ExtractionProgress, ProgressSink
from openaudiocopy.core.planning.plan import ExtractionPlan
from openaudiocopy.core.verification.accuraterip.snapshot import AccurateRipSnapshot
from openaudiocopy.core.verification.ctdb.model import CTDBSnapshot
from openaudiocopy.core.verification.ctdb.submission import CTDBSubmitter
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.outputs.manifest import album_rips


def run_extraction(
    plan: ExtractionPlan,
    drive: AudioDrive,
    cancel: CancellationToken,
    progress: ProgressSink = lambda _: None,
    *,
    provider: AccurateRipProvider | None = None,
    mode: FetchMode = FetchMode.OFFLINE,
    records: ExtractionRecords | None = None,
    ctdb_provider: CTDBProvider | None = None,
    prepared: Callable[[ExtractionPlan], None] | None = None,
    accuraterip: AccurateRipSnapshot | None = None,
    ctdb: CTDBSnapshot | None = None,
    clock: Callable[[], float] | None = None,
    ctdb_submitter: CTDBSubmitter | None = None,
) -> JobResult:
    """Run an extraction the way the application does, through its task catalog.

    Snapshots replace verification lookups, and a clock replaces the progress
    clock, for tests that need either fixed.
    """
    with ExitStack() as overrides:
        if accuraterip is not None or ctdb is not None:
            overrides.enter_context(
                patch(
                    "openaudiocopy.application.extraction_tasks.service.prepare_verification",
                    return_value=VerificationPreparation(accuraterip, ctdb, None),
                )
            )
        if clock is not None:
            overrides.enter_context(
                patch(
                    "openaudiocopy.application.extraction_tasks.service.ExtractionProgress",
                    side_effect=lambda plan, sink: ExtractionProgress(
                        plan, sink, clock=clock
                    ),
                )
            )
        return extract(
            plan,
            drive,
            cancel,
            progress,
            provider,
            mode,
            records,
            ctdb_provider,
            prepared=prepared,
            ctdb_submitter=ctdb_submitter,
        )


def saved_manifest(owner: JobResult | ExtractionPlan) -> dict:
    """Return an extraction's own document from the manifest of its folder."""
    directory = (
        owner.directory if isinstance(owner, JobResult) else owner.output_directory
    )
    assert directory is not None
    for path in sorted(directory.glob("*.json")):
        try:
            rips = album_rips(path.read_bytes())
        except ValueError:
            continue
        for rip in rips:
            if rip["plan"]["job_id"] == owner.job_id:
                return rip
    raise AssertionError(f"No manifest records extraction {owner.job_id}")
