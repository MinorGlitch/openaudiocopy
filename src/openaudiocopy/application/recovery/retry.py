"""Continue a bounded secure read using the original plan and output pipeline."""

from dataclasses import dataclass

from openaudiocopy.core.jobs.model import JobPhase, JobResult
from openaudiocopy.core.models.recovery import RecoveryQuality
from openaudiocopy.core.planning.plan import ExtractionPlan


@dataclass(frozen=True, slots=True)
class RetryOutcome:
    plan: ExtractionPlan
    result: JobResult


def retry_qualities(
    plan: ExtractionPlan, result: JobResult
) -> tuple[RecoveryQuality, ...]:
    if (
        result.saved_audio is None
        or result.phase == JobPhase.COMPLETED
        or any(item.completed for item in result.database_recovery)
    ):
        return ()

    histories = []
    for history in result.saved_audio.attempts:
        owner = next(
            (
                item.work
                for item in result.saved_audio.work
                if item.kind == history.kind
                and item.track == history.track
                and item.work.source.start <= history.source.start
                and history.source.end <= item.work.source.end
            ),
            None,
        )
        if owner is None:
            raise ValueError("Saved recovery history has no work owner")
        histories.append((owner.attempts, history.assessed))

    current = plan.settings.secure.quality
    choices = tuple(
        quality
        for quality in RecoveryQuality
        if quality.attempts >= current.attempts
        and all(
            spent < quality.attempts or not assessed for spent, assessed in histories
        )
    )
    if choices:
        return choices

    # Prefer an available acquisition round. Once those are exhausted, retained
    # originals can still benefit from improved reconstruction on a later Resume.
    if any(item.observations for item in result.saved_audio.attempts):
        return (current,)
    return ()
