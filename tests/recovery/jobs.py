"""Exercise extraction and recovery through the application catalog."""

from collections.abc import Callable
from contextlib import ExitStack
from unittest.mock import patch

from openaudiocopy.application.extraction import extract, extraction_service
from openaudiocopy.application.extraction_tasks.preparation import (
    VerificationPreparation,
)
from openaudiocopy.application.recovery.retry import RetryOutcome
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import AudioDrive
from openaudiocopy.core.jobs.model import JobResult
from openaudiocopy.core.jobs.progress import ExtractionProgress, ProgressSink
from openaudiocopy.core.models.recovery import RecoveryQuality
from openaudiocopy.core.planning.plan import ExtractionPlan
from openaudiocopy.core.verification.accuraterip.snapshot import AccurateRipSnapshot
from openaudiocopy.core.verification.ctdb.model import CTDBSnapshot
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.resources import FetchMode


def start_job(
    plan: ExtractionPlan,
    drive: AudioDrive,
    cancel: CancellationToken,
    progress: ProgressSink = lambda _: None,
    *,
    accuraterip: AccurateRipSnapshot | None = None,
    ctdb: CTDBSnapshot | None = None,
    clock: Callable[[], float] | None = None,
) -> JobResult:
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
        return extract(plan, drive, cancel, progress, None, FetchMode.OFFLINE)


def resume_job(
    plan: ExtractionPlan,
    drive: AudioDrive,
    quality: RecoveryQuality,
    cancel: CancellationToken,
    progress: ProgressSink,
    *,
    accuraterip: AccurateRipProvider | None = None,
    ctdb: CTDBProvider | None = None,
    mode: FetchMode = FetchMode.OFFLINE,
) -> RetryOutcome:
    with extraction_service(plan) as tasks:
        result = tasks.resume(
            plan.job_id,
            drive,
            cancel,
            progress,
            accuraterip,
            mode,
            ctdb,
            quality=quality,
        )
        return RetryOutcome(tasks.store.load(plan.job_id).plan, result)


def recover_job(
    plan: ExtractionPlan,
    drive: AudioDrive,
    cancel: CancellationToken,
    progress: Callable[[str], None],
    *,
    accuraterip: AccurateRipProvider | None,
    ctdb: CTDBProvider | None,
    mode: FetchMode,
) -> RetryOutcome:
    with extraction_service(plan) as tasks:
        result = tasks.recover(
            plan.job_id,
            drive,
            cancel,
            lambda event: progress(event.message),
            accuraterip=accuraterip,
            ctdb=ctdb,
            mode=mode,
        )
        return RetryOutcome(tasks.store.load(plan.job_id).plan, result)
