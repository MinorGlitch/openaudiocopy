"""Divide unresolved ranges without creating new observations or retry quotas."""

from dataclasses import dataclass, replace

from openaudiocopy.core.extraction.samples import PcmBlock
from openaudiocopy.core.extraction.saved_audio import (
    UnresolvedRead,
    subdivision_boundaries,
)
from openaudiocopy.core.models.recovery import (
    RECOVERY_CLEAN_READS,
    ReadObservation,
)
from openaudiocopy.core.models.units import (
    FRAMES_PER_SECTOR,
    SampleFramePosition,
    SampleRange,
)

from .confirmed import ConfirmedAudio, clip_portions


@dataclass(frozen=True, slots=True)
class BlockHistory:
    reading: UnresolvedRead
    # Persisted observations have local IDs, unrelated to the new drive session.
    # Only these live raw IDs can detect a repeated acquisition after splitting.
    seen: frozenset[int]
    restored: bool
    # Keep live control counters on the inherited observations' basis. Audio
    # acceptance uses only the original packets in reading.
    progress: ReadObservation | None = None
    confirmed: tuple[PcmBlock, ...] = ()

    @property
    def accepted_pcm(self) -> bytes | None:
        return ConfirmedAudio(self.reading.source, self.confirmed).agreement().pcm


class SmallerRead(Exception):
    def __init__(self, history: BlockHistory) -> None:
        super().__init__("Continue recovery in smaller blocks")
        self.history = history


def subdivide(history: BlockHistory) -> tuple[BlockHistory, BlockHistory]:
    reading = history.reading
    source = reading.source
    sectors = source.frames // FRAMES_PER_SECTOR
    if (
        source.start % FRAMES_PER_SECTOR
        or source.end % FRAMES_PER_SECTOR
        or sectors < 2
        or reading.attempts < 1
    ):
        raise ValueError("Only attempted multi-sector reads can be subdivided")

    middle = SampleFramePosition(source.start + (sectors // 2) * FRAMES_PER_SECTOR)
    left, right = SampleRange(source.start, middle), SampleRange(middle, source.end)
    # Retained originals may already resolve a child. Check them before issuing
    # more commands. The reader owns their shared allowance. A failure with too few
    # originals is not an ordering assessment and must not recursively split.
    observed = len(reading.observations)
    check_after_reads = observed
    if observed < RECOVERY_CLEAN_READS:
        check_after_reads = RECOVERY_CLEAN_READS
    return (
        replace(
            history,
            confirmed=clip_portions(history.confirmed, left),
            reading=replace(
                reading,
                source=left,
                subdivision_reads=subdivision_boundaries(reading),
                unresolved=(left,),
                assessed=False,
                split_pending=False,
                check_after_reads=check_after_reads,
                needs_following_context=False,
                recovering=True,
            ),
        ),
        replace(
            history,
            confirmed=clip_portions(history.confirmed, right),
            reading=replace(
                reading,
                source=right,
                subdivision_reads=subdivision_boundaries(reading),
                unresolved=(right,),
                assessed=False,
                split_pending=False,
                check_after_reads=check_after_reads,
                inherited_reads=observed,
                needs_following_context=False,
                recovering=True,
            ),
        ),
    )
