"""Local read agreement after original observations have been placed."""

from openaudiocopy.core.models.recovery import RECOVERY_CLEAN_READS
from openaudiocopy.core.models.units import SampleRange


def required_support(
    support: int,
    eligible: int,
    recovery_required: int,
    *,
    ordering_conflict: bool = False,
    clean_required: int = RECOVERY_CLEAN_READS,
) -> int:
    """Keep unknown contributors and disagreements in the recovery decision.

    A known packet end or C2 exclusion is not a competing observation. All other
    originals must agree before the unanimous recovery minimum applies. The
    placement-key requirements are separate. This function is only for already
    positioned values or word-presence votes.
    """
    minimum = recovery_required
    if support == eligible and not ordering_conflict:
        minimum = min(clean_required, recovery_required)
    return max(minimum, eligible // 2 + 1)


def ordering_mask(frames: int, conflicts: tuple[SampleRange, ...]) -> bytearray:
    mask = bytearray(frames)
    for span in conflicts:
        first, last = max(0, span.start), min(frames, span.end)
        if first < last:
            mask[first:last] = b"\x01" * (last - first)
    return mask
