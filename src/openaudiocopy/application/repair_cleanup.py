"""Discard a standalone repair source after checking its ownership and digest."""

from dataclasses import dataclass, replace

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobResult
from openaudiocopy.outputs.repair_audio import blocks, discard_repair_audio


@dataclass(frozen=True, slots=True)
class CleanupOutcome:
    result: JobResult
    error: str = ""


def discard_repair_source(
    result: JobResult, cancel: CancellationToken
) -> CleanupOutcome:
    repair = result.repair_audio
    try:
        if repair is not None:
            for _block in blocks(repair, cancel):
                pass
    except (OSError, ValueError) as error:
        return CleanupOutcome(result, str(error))

    try:
        if repair is not None:
            discard_repair_audio(repair)
            result = replace(result, repair_audio=None)
    except (OSError, ValueError) as error:
        # unlink can succeed before removing its now-empty directory fails.
        # Do not retain a pointer to an owned file that no longer exists.
        if (
            repair is not None
            and not repair.path.exists()
            and not repair.path.is_symlink()
        ):
            result = replace(result, repair_audio=None)
        return CleanupOutcome(result, str(error))
    return CleanupOutcome(result)
