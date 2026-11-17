"""Measure read evidence and request useful comparisons from the secure reader."""

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.models.units import SampleRange

from .agreement import AgreementAssessment, assess_reads
from .alignment import Anchor, Candidate
from .checks import check_recovery
from .reconstruction import Reconstruction


class ReadProgress:
    def __init__(
        self,
        wanted: SampleRange,
        anchor: Anchor | None,
        *,
        align_reads: bool = True,
        inherited_reads: int = 0,
    ) -> None:
        self.wanted = wanted
        self.anchor = anchor
        self.align_reads = align_reads
        self.inherited_reads = inherited_reads
        self.matching_reads = 0
        self.ordering_unresolved: bool | None = None
        self._candidate: Candidate | None = None
        self._block: ReadBlock | None = None
        self._run_length = 0
        self._blocked_pcm: bytes | None = None
        self._checked_pcm: bytes | None = None
        self._checked_support = 0

    def assess(
        self,
        block: ReadBlock | None,
        candidate: Candidate | None,
        observations: list[ReadBlock],
        candidates: list[Candidate],
        required: int,
        cancel: CancellationToken,
        *,
        recovering: bool,
        accepted_pcm: bytes | None,
    ) -> AgreementAssessment:
        self._add(
            block,
            candidate,
            cancel,
            recovering=recovering,
            accepted_pcm=accepted_pcm,
        )
        values = assess_reads(
            candidates,
            self.wanted.frames,
            required,
            cancel,
            unplaced_reads=len(observations) - len(candidates),
        )
        if accepted_pcm is not None:
            self.ordering_unresolved = False
        return values

    def _add(
        self,
        block: ReadBlock | None,
        candidate: Candidate | None,
        cancel: CancellationToken,
        *,
        recovering: bool,
        accepted_pcm: bytes | None,
    ) -> None:
        if (
            block is None
            or candidate is None
            or candidate.has_c2
            or candidate.partial_overlap
            or candidate.shift
        ):
            self._candidate = None
            self._block = None
            self._run_length = self.matching_reads = 0
            if self.ordering_unresolved is False:
                self.ordering_unresolved = None
                self._checked_pcm = None
            return

        previous = self._candidate
        if previous is None or candidate.pcm != previous.pcm:
            self._run_length = 1
            self.matching_reads = 0
        else:
            self._run_length += 1
            if self._run_length == 2:
                assert self._block is not None
                # During recovery, check ordering before counting a recent
                # matching sequence. Clean initial reads are still awaiting
                # confirmation; their diagnostics need no reconstruction.
                located = not recovering or candidate.pcm == accepted_pcm
                if not located:
                    check = check_recovery(
                        [self._block, block],
                        [previous, candidate],
                        self.wanted,
                        self.anchor,
                        cancel,
                        align_reads=self.align_reads,
                        required=2,
                    )
                    located = (
                        not check.ordering_required or check.agreement.pcm is not None
                    )
                if not located:
                    self.ordering_unresolved = True
                    self.matching_reads = 0
                elif candidate.pcm != self._blocked_pcm:
                    self.matching_reads = 2
            elif self.matching_reads:
                self.matching_reads += 1

        self._candidate = candidate
        self._block = block
        if (
            self.ordering_unresolved is False
            and candidate.pcm != self._checked_pcm
            and accepted_pcm is None
        ):
            # A new contradiction invalidates the earlier successful ordering,
            # even if the positional vote is now incomplete. Keep its value key:
            # unchanged values alone do not justify another full comparison.
            self.ordering_unresolved = None

    def needs_comparison(
        self, pcm: bytes, independent_reads: int, required: int, minimum_support: int
    ) -> bool:
        if self._checked_pcm != pcm:
            return True
        if self._checked_support < required <= minimum_support:
            return True
        return (
            self.ordering_unresolved is not False
            and self.matching_reads >= required
            and self.matching_reads * 2 > independent_reads
        )

    def compared(
        self,
        check: Reconstruction,
        independent_reads: int,
        required: int,
        pcm: bytes | None,
        minimum_support: int,
    ) -> None:
        unresolved = check.ordering_required and check.agreement.pcm is None
        self.ordering_unresolved = unresolved
        self._checked_pcm = pcm
        self._checked_support = minimum_support
        if (
            unresolved
            and self.matching_reads >= required
            and self.matching_reads * 2 > independent_reads
            and self._candidate is not None
        ):
            # A majority sequence that still fails ordering cannot become useful
            # merely by repeating. A different sequence starts a new comparison.
            self._blocked_pcm = self._candidate.pcm
            self.matching_reads = 0
