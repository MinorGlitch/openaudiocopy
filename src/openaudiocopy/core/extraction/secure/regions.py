"""Retain confirmed portions without changing a failed packet's coordinates."""

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.samples import PcmBlock
from openaudiocopy.core.models.recovery import RECOVERY_AGREEMENTS
from openaudiocopy.core.models.units import (
    FRAMES_PER_SECTOR,
    SampleFramePosition,
    SampleRange,
)

from .agreement import compare_reads
from .alignment import Anchor, align_read
from .reconstruction import reconstruct


def confirm_packet(
    observations: tuple[ReadBlock, ...],
    source: SampleRange,
    anchor: Anchor | None,
    cancel: CancellationToken,
) -> tuple[PcmBlock, ...]:
    """Apply normal recovery to the entire original packet, including its gaps.

    Every observation remains in the acceptance threshold. Confirmed spans keep
    the positions established by this reconstruction, even when a discontinuity
    occurs before them. Unresolved frames never appear in the returned audio.
    """
    if not source.frames or len(observations) < RECOVERY_AGREEMENTS:
        return ()

    repaired = reconstruct(
        list(observations), source, anchor, RECOVERY_AGREEMENTS, cancel
    )
    agreement = repaired.agreement
    if not repaired.ordering_required:
        candidates = [
            candidate
            for block in observations
            if (
                candidate := align_read(
                    block, source, anchor, FRAMES_PER_SECTOR, cancel
                )
            )
            is not None
        ]
        agreement = compare_reads(
            candidates,
            source.frames,
            RECOVERY_AGREEMENTS,
            cancel,
            unplaced_reads=len(observations) - len(candidates),
        )

    return tuple(
        PcmBlock(
            SampleFramePosition(source.start + portion.start),
            portion.pcm,
            observed=True,
        )
        for portion in agreement.confirmed
    )
