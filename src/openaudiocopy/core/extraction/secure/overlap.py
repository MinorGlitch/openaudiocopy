"""Keep one delivered tail accountable to later independent overlap reads."""

from dataclasses import replace
from enum import Enum, auto

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock, ReadRequest
from openaudiocopy.core.extraction.saved_audio import (
    MAX_PREVIOUS_ATTEMPTS,
    PreviousRead,
    UnresolvedRead,
    subdivision_boundaries,
)
from openaudiocopy.core.models.recovery import RECOVERY_AGREEMENTS
from openaudiocopy.core.models.units import (
    FRAMES_PER_SECTOR,
    SampleFramePosition,
    SampleRange,
)

from .alignment import Anchor, align_read
from .anchor_evidence import competing_anchor_reads
from .checks import check_recovery


class PreviousReadLimit(Exception):
    """A predecessor cannot accumulate an unbounded chain of later reads."""


class OverlapResult(Enum):
    UNCHANGED = auto()
    UNCONFIRMED = auto()
    CONFLICTING = auto()


class PreviousOverlap:
    def __init__(
        self,
        previous: PreviousRead,
        live_ids: frozenset[int] = frozenset(),
    ) -> None:
        self.previous = previous
        # Saved IDs are local to this history. Only live transport IDs can
        # identify another packet from the same grouped acquisition.
        self.live_ids = set(live_ids)
        self.changed = True
        self.conflicting_ranges: tuple[SampleRange, ...] = ()
        self.ordering_conflicts: tuple[SampleRange, ...] = ()

    @classmethod
    def completed(
        cls,
        reading: UnresolvedRead,
        pcm: bytes,
        live_ids: frozenset[int],
        frames: int,
    ) -> PreviousOverlap:
        tail = min(frames, len(pcm) // 4)
        source = SampleRange(
            SampleFramePosition(reading.source.end - tail), reading.source.end
        )
        return cls(
            PreviousRead(
                source=source,
                pcm=pcm[-tail * 4 :],
                attempts=reading.attempts,
                observations=tuple(
                    replace(block, acquisition_id=index + 1)
                    for index, block in enumerate(reading.observations)
                ),
                completed_read_count=len(reading.observations),
                subdivision_reads=subdivision_boundaries(reading),
            ),
            live_ids,
        )

    def covers(self, request: ReadRequest) -> bool:
        return (
            request.start * FRAMES_PER_SECTOR <= self.previous.source.start
            and (request.start + request.count) * FRAMES_PER_SECTOR
            >= self.previous.source.end
        )

    def require_room(self, requests: tuple[ReadRequest, ...]) -> None:
        required = sum(self.covers(request) for request in requests)
        if self.previous.attempts + required > MAX_PREVIOUS_ATTEMPTS:
            raise PreviousReadLimit

    def started(self, request: ReadRequest) -> None:
        self.require_room((request,))
        if self.covers(request):
            self.previous = replace(self.previous, attempts=self.previous.attempts + 1)

    def received(self, block: ReadBlock | None, *, collected: bool = False) -> None:
        if (
            block is None
            or not block.fresh
            or block.acquisition_id is None
            or block.acquisition_id in self.live_ids
        ):
            return
        if (
            block.start * FRAMES_PER_SECTOR > self.previous.source.start
            or block.start * FRAMES_PER_SECTOR + len(block.pcm) // 4
            < self.previous.source.end
        ):
            return
        assert block.acquisition_id is not None
        previous = self.previous
        if len(previous.observations) >= MAX_PREVIOUS_ATTEMPTS or (
            collected and previous.attempts >= MAX_PREVIOUS_ATTEMPTS
        ):
            raise PreviousReadLimit
        self.live_ids.add(block.acquisition_id)
        self.previous = replace(
            previous,
            attempts=previous.attempts + int(collected),
            observations=(
                *previous.observations,
                replace(block, acquisition_id=len(previous.observations) + 1),
            ),
        )
        self.changed = True

    def has_unplaced_reads(self, cancel: CancellationToken) -> bool:
        """Unplaced new overlap keeps recovery on its ordinary read schedule.

        A few unplaced reads can become a corroborated anchor challenge later.
        Early completion must not shorten that opportunity. This only schedules
        a comparison; check() still decides whether the preceding tail is valid.
        """
        previous = self.previous
        anchor = Anchor(previous.source.start, previous.pcm)
        return any(
            align_read(block, previous.source, anchor, FRAMES_PER_SECTOR, cancel)
            is None
            for block in previous.observations[previous.completed_read_count :]
        )

    def check(self, cancel: CancellationToken) -> OverlapResult:
        if not self.changed:
            return OverlapResult.UNCHANGED
        previous = self.previous
        anchor = Anchor(previous.source.start, previous.pcm)
        if competing_anchor_reads(
            list(previous.observations), anchor, RECOVERY_AGREEMENTS, cancel
        ):
            self.ordering_conflicts = (
                SampleRange(
                    SampleFramePosition(0),
                    SampleFramePosition(previous.source.frames),
                ),
            )
            # More reads against the same disputed anchor cannot establish
            # which position is correct. Invalidate it before another delivery.
            return OverlapResult.CONFLICTING
        candidates = []
        differs = False
        for index, block in enumerate(previous.observations):
            candidate = align_read(
                block, previous.source, anchor, FRAMES_PER_SECTOR, cancel
            )
            if candidate is not None:
                candidates.append(candidate)
                if (
                    index >= previous.completed_read_count
                    and candidate.pcm != previous.pcm
                    and (
                        candidate.c2 is None
                        or any(
                            not candidate.c2[frame]
                            and candidate.pcm[frame * 4 : frame * 4 + 4]
                            != previous.pcm[frame * 4 : frame * 4 + 4]
                            for frame in range(previous.source.frames)
                        )
                    )
                ):
                    differs = True
        if not differs:
            self.changed = False
            return OverlapResult.UNCHANGED

        result = check_recovery(
            list(previous.observations),
            candidates,
            previous.source,
            anchor,
            cancel,
            align_reads=True,
            inherited_reads=len(previous.observations),
            subdivision_reads=previous.subdivision_reads,
            position_disputed=True,
        )
        self.conflicting_ranges = result.agreement.conflicting_ranges
        self.ordering_conflicts = result.agreement.ordering_conflicts
        if result.anchor_conflict:
            return OverlapResult.CONFLICTING

        # A clean-cycle result must satisfy the ordinary recovery rules once a
        # later placed read disagrees. A tie or insufficient support cannot
        # preserve the old sample merely because no replacement has won yet.
        for portion in result.agreement.confirmed:
            first = portion.start * 4
            if portion.pcm != previous.pcm[first : first + len(portion.pcm)]:
                return OverlapResult.CONFLICTING
        if result.agreement.pcm is None:
            return OverlapResult.UNCONFIRMED
        self.changed = False
        return OverlapResult.UNCHANGED
