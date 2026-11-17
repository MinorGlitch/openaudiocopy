"""One recovery check for live reads and interrupted comparisons."""

import logging
import time
from dataclasses import replace

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.models.recovery import RECOVERY_AGREEMENTS
from openaudiocopy.core.models.units import SampleRange

from .agreement import compare_reads
from .alignment import Anchor, Candidate, displaced_overlap
from .anchor_evidence import competing_anchor_reads
from .reconstruction import Reconstruction, reconstruct, unresolved_anchor
from .templates import preserves_and_extends

logger = logging.getLogger(__name__)


def check_recovery(
    observations: list[ReadBlock],
    candidates: list[Candidate],
    wanted: SampleRange,
    anchor: Anchor | None,
    cancel: CancellationToken,
    *,
    align_reads: bool = True,
    required: int = RECOVERY_AGREEMENTS,
    inherited_reads: int = 0,
    prepare_candidate: bool = False,
) -> Reconstruction:
    """Measure the shared check without changing its inputs or acceptance rules."""
    diagnostic = logger.isEnabledFor(logging.DEBUG)
    details = {
        "source_start_frame": wanted.start,
        "source_end_frame": wanted.end,
        "observations": len(observations),
    }
    if diagnostic:
        logger.debug(
            "Recovery check started",
            extra={**details, "read_event": "recovery_check_started"},
        )
    started = time.monotonic()
    cpu_started = time.thread_time()
    try:
        result = _check_recovery(
            observations,
            candidates,
            wanted,
            anchor,
            cancel,
            align_reads=align_reads,
            required=required,
            inherited_reads=inherited_reads,
            prepare_candidate=prepare_candidate,
        )
    except BaseException as error:
        if diagnostic:
            logger.debug(
                "Recovery check interrupted",
                extra={
                    **details,
                    "read_event": "recovery_check_interrupted",
                    "elapsed_seconds": time.monotonic() - started,
                    "cpu_seconds": time.thread_time() - cpu_started,
                    "error_code": type(error).__name__,
                },
            )
        raise
    if diagnostic:
        logger.debug(
            "Recovery check completed",
            extra={
                **details,
                "read_event": "recovery_check_completed",
                "elapsed_seconds": time.monotonic() - started,
                "cpu_seconds": time.thread_time() - cpu_started,
                "unresolved_frames": sum(
                    span.frames for span in result.agreement.unresolved
                ),
            },
        )
    return result


def _check_recovery(
    observations: list[ReadBlock],
    candidates: list[Candidate],
    wanted: SampleRange,
    anchor: Anchor | None,
    cancel: CancellationToken,
    *,
    align_reads: bool = True,
    required: int = RECOVERY_AGREEMENTS,
    inherited_reads: int = 0,
    prepare_candidate: bool = False,
) -> Reconstruction:
    # Accurate-stream capability is not proof that a damaged command returned
    # its requested position. Positive contradictory overlap disables nominal
    # starts for that original. It can still contribute separately placed
    # fragments; every original remains in the acceptance threshold.
    unplaced_starts = frozenset(
        block.acquisition_id
        for block in observations
        if block.acquisition_id is not None and displaced_overlap(block, anchor, cancel)
    )
    if (
        not align_reads
        and anchor is not None
        and unplaced_starts
        and competing_anchor_reads(observations, anchor, required, cancel)
    ):
        return unresolved_anchor(wanted)

    def assess(
        context: Anchor | None,
        conflicts: tuple[SampleRange, ...] = (),
    ) -> Reconstruction:
        result = reconstruct(
            observations,
            wanted,
            context,
            required,
            cancel,
            nominal_reads_from=inherited_reads,
            unplaced_starts=unplaced_starts,
            prepare_candidate=prepare_candidate,
            output_conflicts=conflicts,
        )
        if not result.ordering_required:
            agreement = compare_reads(
                candidates,
                wanted.frames,
                required,
                cancel,
                unplaced_reads=len(observations) - len(candidates),
                ordering_conflicts=result.agreement.ordering_conflicts,
            )
            result = replace(result, agreement=agreement)
        return result

    result = assess(anchor if align_reads else None)

    # Accurate-stream reads normally use their requested addresses. Damaged
    # starts can still need preceding accepted audio to recover ordering. Both
    # paths must account for every warning before comparing their accepted PCM.
    if not align_reads and anchor is not None and result.agreement.pcm is None:
        alternative = assess(anchor)
        if alternative.anchor_conflict:
            return alternative
        while True:
            conflicts = result.agreement.retaining_ordering_conflicts(
                alternative.agreement
            ).ordering_conflicts
            if (
                result.agreement.ordering_conflicts == conflicts
                and alternative.agreement.ordering_conflicts == conflicts
            ):
                break
            if result.agreement.ordering_conflicts != conflicts:
                previous = result.agreement
                result = assess(None, conflicts)
                result = replace(
                    result, agreement=result.agreement.retaining_conflicts(previous)
                )
            if alternative.agreement.ordering_conflicts != conflicts:
                previous = alternative.agreement
                alternative = assess(anchor, conflicts)
                alternative = replace(
                    alternative,
                    agreement=alternative.agreement.retaining_conflicts(previous),
                )
            if alternative.anchor_conflict:
                return alternative

        if preserves_and_extends(result.agreement, alternative.agreement, cancel):
            return replace(
                alternative,
                agreement=alternative.agreement.retaining_conflicts(result.agreement),
            )

    return result
