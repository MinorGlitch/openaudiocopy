"""Select complete observed stereo frames; never synthesize bitwise repairs."""

import struct
from collections import Counter
from dataclasses import dataclass, replace

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.samples import PcmBlock
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange

from .alignment import Candidate
from .confidence import ordering_mask, required_support
from .ordering_evidence import merge_ordering_conflicts

VOTE_FRAMES = 256


@dataclass(frozen=True, slots=True)
class ReadAgreement:
    pcm: bytes | None
    unresolved: tuple[SampleRange, ...]
    minimum_support: int = 0
    maximum_deficit: int = 0
    portions: tuple[PcmBlock, ...] = ()
    # A selected frame has a clean, placed alternative in another acquisition.
    # This records disagreement; it does not identify which value is correct.
    conflicting_ranges: tuple[SampleRange, ...] = ()
    ordering_conflicts: tuple[SampleRange, ...] = ()

    def retaining_conflicts(self, previous: ReadAgreement) -> ReadAgreement:
        """Retain disputes when a compatible check preserves the selected PCM."""
        ranges: list[SampleRange] = []
        for span in sorted(
            (*previous.conflicting_ranges, *self.conflicting_ranges),
            key=lambda item: item.start,
        ):
            if ranges and span.start <= ranges[-1].end:
                old = ranges.pop()
                span = SampleRange(old.start, max(old.end, span.end))
            ranges.append(span)
        return replace(
            self, conflicting_ranges=tuple(ranges)
        ).retaining_ordering_conflicts(previous)

    def retaining_ordering_conflicts(self, previous: ReadAgreement) -> ReadAgreement:
        """Ordering uncertainty survives even when a different PCM result wins."""
        ranges = merge_ordering_conflicts(
            tuple((span.start, span.end) for span in previous.ordering_conflicts),
            tuple((span.start, span.end) for span in self.ordering_conflicts),
        )
        return replace(
            self,
            ordering_conflicts=tuple(
                SampleRange(SampleFramePosition(first), SampleFramePosition(end))
                for first, end in ranges
            ),
        )

    @property
    def confirmed(self) -> tuple[PcmBlock, ...]:
        """Accepted audio at frame positions relative to the requested range."""
        if self.pcm is not None:
            return (PcmBlock(SampleFramePosition(0), self.pcm, observed=True),)
        return self.portions

    @classmethod
    def from_selection(
        cls,
        pcm: bytes,
        unresolved: tuple[SampleRange, ...],
        *,
        minimum_support: int = 0,
        maximum_deficit: int = 0,
        conflicting_ranges: tuple[SampleRange, ...] = (),
        ordering_conflicts: tuple[SampleRange, ...] = (),
    ) -> ReadAgreement:
        """Expose only selected frames; never expose placeholders for missing audio.

        Keeping the packet's coordinates matters when sample omissions or repeats
        precede a confirmed span. Reconstructing that span again on its own would
        lose the ordering established from the packet's beginning.
        """
        portions = []
        if unresolved:
            first = SampleFramePosition(0)
            end = SampleFramePosition(len(pcm) // 4)
            for missing in (*unresolved, SampleRange(end, end)):
                if first < missing.start:
                    portions.append(
                        PcmBlock(
                            first, pcm[first * 4 : missing.start * 4], observed=True
                        )
                    )
                first = missing.end

        return cls(
            pcm=None if unresolved else pcm,
            unresolved=unresolved,
            minimum_support=minimum_support,
            maximum_deficit=maximum_deficit,
            portions=tuple(portions),
            conflicting_ranges=tuple(conflicting_ranges),
            ordering_conflicts=tuple(ordering_conflicts),
        )


@dataclass(frozen=True, slots=True)
class AgreementAssessment:
    unresolved_frames: int
    minimum_support: int
    maximum_deficit: int
    # Complete positional vote, used only to schedule ordering comparisons.
    # Diagnostics cannot publish it or bypass the reader's acceptance round.
    comparison_pcm: bytes | None = None
    has_conflicts: bool = False


def assess_reads(
    candidates: list[Candidate],
    frames: int,
    required: int,
    cancel: CancellationToken,
    *,
    unplaced_reads: int = 0,
) -> AgreementAssessment:
    """Measure votes and identify unchanged values for ordering diagnostics."""
    result = compare_reads(
        candidates,
        frames,
        required,
        cancel,
        unplaced_reads=unplaced_reads,
    )
    return AgreementAssessment(
        unresolved_frames=sum(span.frames for span in result.unresolved),
        minimum_support=result.minimum_support,
        maximum_deficit=result.maximum_deficit,
        comparison_pcm=result.pcm,
        has_conflicts=bool(result.conflicting_ranges),
    )


def compare_reads(
    candidates: list[Candidate],
    frames: int,
    required: int,
    cancel: CancellationToken,
    *,
    unplaced_reads: int = 0,
    ordering_conflicts: tuple[SampleRange, ...] = (),
) -> ReadAgreement:
    """Require a strict majority and an explicit minimum independent count.

    The caller admits only distinct fresh acquisitions with established relative
    alignment. C2-marked frames contribute no vote. Ranges are relative to the
    requested block. The output contains complete observed stereo frames.
    """
    if frames <= 0 or required < 1 or unplaced_reads < 0:
        raise ValueError(
            "ReadAgreement needs a nonempty block and a positive observation count"
        )

    if any(
        len(c.pcm) != frames * 4 or (c.c2 is not None and len(c.c2) != frames)
        for c in candidates
    ):
        raise ValueError("Candidate geometry does not match the requested block")

    if not candidates:
        return ReadAgreement(
            pcm=None,
            unresolved=(
                SampleRange(SampleFramePosition(0), SampleFramePosition(frames)),
            ),
            maximum_deficit=required_support(
                0,
                unplaced_reads,
                required,
                ordering_conflict=bool(ordering_conflicts),
            ),
            ordering_conflicts=ordering_conflicts,
        )

    cancel.check()

    if not ordering_conflicts and all(
        c.pcm == candidates[0].pcm and not c.has_c2 for c in candidates
    ):
        return _unanimous(
            candidates[0].pcm,
            len(candidates),
            required,
            unplaced_reads,
        )

    output = bytearray(frames * 4)
    unresolved: list[SampleRange] = []
    minimum_support = len(candidates)
    maximum_deficit = 0
    conflicting_ranges: list[SampleRange] = []
    order_mask = ordering_mask(frames, ordering_conflicts)
    for start in range(0, frames, VOTE_FRAMES):
        cancel.check()
        end = min(start + VOTE_FRAMES, frames)
        parts = [
            Candidate(
                pcm=c.pcm[start * 4 : end * 4],
                c2=c.c2[start:end] if c.c2 is not None else None,
            )
            for c in candidates
        ]
        # Local damage must not force frame-by-frame voting over clean spans.
        # Keep every observation and unplaced reads in the majority threshold.
        local_order = order_mask[start:end]
        if not any(local_order) and all(
            c.pcm == parts[0].pcm and not c.has_c2 for c in parts
        ):
            result = _unanimous(
                parts[0].pcm,
                len(parts),
                required,
                unplaced_reads,
            )
        else:
            result = _vote_frames(
                parts,
                end - start,
                required,
                unplaced_reads,
                local_order,
            )

        minimum_support = min(minimum_support, result.minimum_support)
        maximum_deficit = max(maximum_deficit, result.maximum_deficit)
        for span in result.conflicting_ranges:
            first, last = start + span.start, start + span.end
            if conflicting_ranges and conflicting_ranges[-1].end == first:
                first = conflicting_ranges.pop().start
            conflicting_ranges.append(
                SampleRange(SampleFramePosition(first), SampleFramePosition(last))
            )

        for portion in result.confirmed:
            first = start + portion.start
            output[first * 4 : (first + portion.frames) * 4] = portion.pcm
        for span in result.unresolved:
            first, last = start + span.start, start + span.end
            if unresolved and unresolved[-1].end == first:
                first = unresolved.pop().start
            unresolved.append(
                SampleRange(SampleFramePosition(first), SampleFramePosition(last))
            )

    cancel.check()
    return ReadAgreement.from_selection(
        pcm=bytes(output),
        unresolved=tuple(unresolved),
        minimum_support=minimum_support,
        maximum_deficit=maximum_deficit,
        conflicting_ranges=tuple(conflicting_ranges),
        ordering_conflicts=ordering_conflicts,
    )


def _unanimous(
    pcm: bytes,
    support: int,
    required: int,
    unplaced_reads: int,
) -> ReadAgreement:
    needed = required_support(support, support + unplaced_reads, required)
    if support >= needed:
        return ReadAgreement(pcm=pcm, unresolved=(), minimum_support=support)

    return ReadAgreement(
        pcm=None,
        unresolved=(
            SampleRange(SampleFramePosition(0), SampleFramePosition(len(pcm) // 4)),
        ),
        minimum_support=support,
        maximum_deficit=needed - support,
    )


def _vote_frames(
    candidates: list[Candidate],
    frames: int,
    required: int,
    unplaced_reads: int,
    order_mask: bytearray,
) -> ReadAgreement:
    """Scalar fallback over a bounded chunk; the caller checks cancellation."""
    output = bytearray(frames * 4)
    unresolved: list[SampleRange] = []
    missing_start: int | None = None
    minimum_support = len(candidates)
    maximum_deficit = 0
    conflicting_ranges: list[SampleRange] = []
    words = [struct.iter_unpack("<I", candidate.pcm) for candidate in candidates]

    for position, values in enumerate(zip(*words, strict=True)):
        counts = Counter(
            value[0]
            for value, candidate in zip(values, candidates, strict=True)
            if candidate.c2 is None or not candidate.c2[position]
        )
        winner, count = counts.most_common(1)[0] if counts else (0, 0)
        minimum_support = min(minimum_support, count)
        needed = required_support(
            count,
            counts.total() + unplaced_reads,
            required,
            ordering_conflict=bool(order_mask[position]),
        )
        maximum_deficit = max(maximum_deficit, needed - count)
        accepted = count >= needed

        if accepted:
            if len(counts) > 1:
                first = SampleFramePosition(position)
                if conflicting_ranges and conflicting_ranges[-1].end == first:
                    first = conflicting_ranges.pop().start
                conflicting_ranges.append(
                    SampleRange(first, SampleFramePosition(position + 1))
                )
            struct.pack_into("<I", output, position * 4, winner)

            if missing_start is not None:
                unresolved.append(
                    SampleRange(
                        SampleFramePosition(missing_start),
                        SampleFramePosition(position),
                    )
                )
                missing_start = None
        elif missing_start is None:
            missing_start = position

    if missing_start is not None:
        unresolved.append(
            SampleRange(SampleFramePosition(missing_start), SampleFramePosition(frames))
        )

    return ReadAgreement.from_selection(
        pcm=bytes(output),
        unresolved=tuple(unresolved),
        minimum_support=minimum_support,
        maximum_deficit=maximum_deficit,
        conflicting_ranges=tuple(conflicting_ranges),
    )
