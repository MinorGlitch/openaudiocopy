"""One recovery check for live reads and interrupted comparisons."""

import logging
import time
from dataclasses import replace

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.samples import PcmBlock
from openaudiocopy.core.models.recovery import RECOVERY_AGREEMENTS
from openaudiocopy.core.models.units import (
    FRAMES_PER_SECTOR,
    SampleFramePosition,
    SampleRange,
)

from .agreement import ReadAgreement, compare_reads
from .alignment import Anchor, Candidate, align_read, displaced_overlap
from .anchor_evidence import competing_anchor_reads
from .confirmed import ConfirmedAudio, clip_sources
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
    subdivision_reads: tuple[int, ...] = (),
    rejected_originals: int = 0,
    position_disputed: bool = False,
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
        result = _assess_originals(
            observations,
            candidates,
            wanted,
            anchor,
            cancel,
            align_reads=align_reads,
            required=required,
            inherited_reads=inherited_reads,
            prepare_candidate=prepare_candidate,
            subdivision_reads=subdivision_reads,
            rejected_originals=rejected_originals,
            position_disputed=position_disputed,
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


def _assess_originals(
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
    subdivision_reads: tuple[int, ...] = (),
    rejected_originals: int = 0,
    position_disputed: bool = False,
) -> Reconstruction:
    cancel.check()
    boundaries = []
    if position_disputed:
        boundaries = sorted({0, *subdivision_reads, inherited_reads, len(observations)})
        if anchor is None:
            return unresolved_anchor(wanted)
        if len(boundaries) > 2:
            identities = {block.acquisition_id for block in observations if block.fresh}
            if None in identities or len(identities) != len(observations):
                return unresolved_anchor(wanted)
        align_reads = True
        inherited_reads = len(observations)

    if rejected_originals:
        if not 0 < rejected_originals <= len(observations):
            raise ValueError("Invalid number of originals at withdrawal")
        identities = {block.acquisition_id for block in observations if block.fresh}
        if None in identities or len(identities) != len(observations):
            span = SampleRange(
                SampleFramePosition(0), SampleFramePosition(wanted.frames)
            )
            return Reconstruction(
                ordering_required=False, agreement=ReadAgreement(None, (span,))
            )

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
    if (
        len(boundaries) > 2
        and result.agreement.confirmed
        and _conflicting_subdivision_reads(
            observations,
            boundaries,
            result.agreement.confirmed,
            wanted,
            anchor,
            cancel,
            required=required,
        )
    ):
        conflict = unresolved_anchor(wanted)
        return replace(
            conflict,
            agreement=conflict.agreement.retaining_conflicts(result.agreement),
        )

    if rejected_originals and result.agreement.confirmed:
        result = _check_new_originals(
            result,
            observations[rejected_originals:],
            wanted,
            anchor,
            cancel,
            align_reads=align_reads,
            inherited_reads=max(0, inherited_reads - rejected_originals),
            required=required,
        )
    return result


def _conflicting_subdivision_reads(
    observations: list[ReadBlock],
    boundaries: list[int],
    proposed: tuple[PcmBlock, ...],
    wanted: SampleRange,
    anchor: Anchor | None,
    cancel: CancellationToken,
    *,
    required: int,
) -> bool:
    # Any consecutive generations may have independently established a
    # placement. Subdivision can split a quorum across generations, and
    # later, fully flagged packets can obscure an earlier quorum.
    positioned = [proposed]
    for index, start in enumerate(boundaries[:-1]):
        for end in boundaries[index + 1 :]:
            if end - start < required or (start == 0 and end == len(observations)):
                continue
            subset = _assess_subset(
                observations[start:end],
                wanted,
                anchor,
                cancel,
                align_reads=True,
                inherited_reads=end - start,
                required=required,
            )
            if subset.anchor_conflict:
                return True
            portions = subset.agreement.confirmed
            if portions and portions not in positioned:
                if any(
                    _corroborated_portions(wanted, known, portions, cancel) is None
                    for known in positioned
                ):
                    return True
                positioned.append(portions)
    return False


def _assess_subset(
    originals: list[ReadBlock],
    wanted: SampleRange,
    anchor: Anchor | None,
    cancel: CancellationToken,
    *,
    align_reads: bool,
    inherited_reads: int,
    required: int,
) -> Reconstruction:
    candidates = [
        candidate
        for block in originals
        if (
            candidate := align_read(
                block,
                wanted,
                anchor if align_reads else None,
                FRAMES_PER_SECTOR,
                cancel,
            )
        )
        is not None
    ]
    return _check_recovery(
        originals,
        candidates,
        wanted,
        anchor,
        cancel,
        align_reads=align_reads,
        required=required,
        inherited_reads=inherited_reads,
        prepare_candidate=False,
    )


def _check_new_originals(
    result: Reconstruction,
    new: list[ReadBlock],
    wanted: SampleRange,
    anchor: Anchor | None,
    cancel: CancellationToken,
    *,
    align_reads: bool,
    inherited_reads: int,
    required: int,
) -> Reconstruction:
    # A partial comparison previously contradicted and withdrew accepted PCM.
    # Keep all originals in the main comparison. Also require independently
    # placed audio acquired since the withdrawal to corroborate the result.
    if len(new) >= required:
        fresh = _assess_subset(
            new,
            wanted,
            anchor,
            cancel,
            align_reads=align_reads,
            inherited_reads=inherited_reads,
            required=required,
        )
        agreement = result.agreement.retaining_conflicts(fresh.agreement)
        result = replace(
            result,
            agreement=agreement,
            anchor_conflict=result.anchor_conflict or fresh.anchor_conflict,
        )
        corroborated = (
            _corroborated_portions(
                wanted, agreement.confirmed, fresh.agreement.confirmed, cancel
            )
            or ()
        )
    else:
        corroborated = ()

    checked = (
        ConfirmedAudio(wanted, corroborated)
        .agreement()
        .retaining_conflicts(result.agreement)
    )
    return replace(
        result, agreement=checked, sources=clip_sources(result.sources, corroborated)
    )


def _corroborated_portions(
    wanted: SampleRange,
    original: tuple[PcmBlock, ...],
    recent: tuple[PcmBlock, ...],
    cancel: CancellationToken,
) -> tuple[PcmBlock, ...] | None:
    """Return the agreed intersection, or None for conflicting positioned PCM."""
    portions = []
    left = right = 0
    while left < len(original) and right < len(recent):
        cancel.check()
        a, b = original[left], recent[right]
        a_end, b_end = a.start + a.frames, b.start + b.frames
        first, end = max(a.start, b.start), min(a_end, b_end)
        if first < end:
            pcm = a.pcm[(first - a.start) * 4 : (end - a.start) * 4]
            if pcm != b.pcm[(first - b.start) * 4 : (end - b.start) * 4]:
                # The two independent checks disagree on positioned audio.
                # A smaller request may resolve the disagreement.
                return None
            portions.append(
                PcmBlock(SampleFramePosition(wanted.start + first), pcm, observed=True)
            )
        if a_end <= b_end:
            left += 1
        if b_end <= a_end:
            right += 1
    return tuple(portions)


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
