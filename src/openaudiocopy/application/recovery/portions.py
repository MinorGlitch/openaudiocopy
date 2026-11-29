"""Separate independently confirmed portions from a packet's uncertain samples."""

from collections.abc import Callable
from dataclasses import dataclass, replace

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.saved_audio import SavedReadBlock, UnresolvedRead
from openaudiocopy.core.extraction.secure.alignment import (
    Anchor,
    align_read,
    displaced_overlap,
)
from openaudiocopy.core.extraction.secure.checks import check_recovery
from openaudiocopy.core.extraction.secure.confirmed import (
    ConfirmedAudio,
    ConflictingAudio,
)
from openaudiocopy.core.extraction.secure.reconstruction import Reconstruction
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.outputs.saved_audio import SavedTrackAudio


@dataclass(frozen=True, slots=True)
class CandidatePortions:
    pcm: bytes
    uncertain: tuple[SampleRange, ...]
    conflicting: tuple[SampleRange, ...]
    ordering_conflicts: tuple[SampleRange, ...]


def candidate_portions(
    saved: SavedTrackAudio,
    record: SavedReadBlock,
    wanted: SampleRange,
    pcm: bytes,
    cancel: CancellationToken,
    *,
    media_id: str,
    align: bool,
    record_conflicts: Callable[[tuple[SampleRange, ...]], None],
    record_ordering_conflicts: Callable[[tuple[SampleRange, ...]], None],
    prepare_candidate: bool = False,
) -> CandidatePortions:
    if not record.source.start <= wanted.start < wanted.end <= record.source.end:
        raise ValueError("Candidate request is outside its saved block")
    if len(pcm) != wanted.frames * 4:
        raise ValueError("Candidate PCM does not cover its requested range")
    output = bytearray(pcm)
    accepted = bytearray(wanted.frames)
    conflicts: list[SampleRange] = []
    ordering_conflicts: list[SampleRange] = []

    def overlay_confirmed(confirmed: ConfirmedAudio) -> None:
        for block in confirmed.portions:
            portion = block.within(wanted)
            if portion is None:
                continue
            first = portion.start - wanted.start
            end = first + portion.frames
            output[first * 4 : end * 4] = portion.pcm
            accepted[first:end] = bytes([1]) * portion.frames

    overlay_confirmed(ConfirmedAudio(wanted, saved.accepted_portions(wanted, cancel)))
    # Accepted-prefix reuse can split an attempt without splitting the saved
    # candidate block. Replay each retained history in its own original context,
    # including inherited-read restrictions, before clipping to this request.
    sources = sorted(
        (
            attempt.source
            for attempt in saved.store.snapshot().attempts
            if attempt.kind == saved.kind
            and attempt.track == saved.track
            and attempt.source.start < wanted.end
            and wanted.start < attempt.source.end
        ),
        key=lambda source: source.start,
    )
    if any(
        left.end > right.start
        for left, right in zip(sources, sources[1:], strict=False)
    ):
        raise ValueError("Candidate read histories overlap")
    for source in sources:
        cancel.check()
        prior = saved.previous(source, media_id, cancel)
        if prior is None:
            raise ValueError("Candidate read history disappeared")
        first = max(source.start, wanted.start)
        end = min(source.end, wanted.end)
        accepted[first - wanted.start : end - wanted.start] = bytes(end - first)
        begin_byte = (first - wanted.start) * 4
        end_byte = (end - wanted.start) * 4
        output[begin_byte:end_byte] = pcm[begin_byte:end_byte]
        if prior.split_pending:
            # Offline refinement cannot settle a split. Its parent comparison
            # is finished; leave this interval uncertain until child preflight.
            continue
        confirmed, result = _check_history(
            saved,
            prior,
            cancel,
            align=align,
            prepare_candidate=prepare_candidate,
            record_conflicts=record_conflicts,
            record_ordering_conflicts=record_ordering_conflicts,
        )
        conflicts.extend(_absolute(source, result.agreement.conflicting_ranges))
        ordering_conflicts.extend(
            _absolute(source, result.agreement.ordering_conflicts)
        )
        candidate = result.candidate
        if candidate is not None:
            for word in range((first - wanted.start) * 2, (end - wanted.start) * 2):
                if word % 128 == 0:
                    cancel.check()
                position = (wanted.start - source.start) * 2 + word
                if candidate.available[position]:
                    output[word * 2 : word * 2 + 2] = candidate.pcm[
                        position * 2 : position * 2 + 2
                    ]
        overlay_confirmed(confirmed)

    unknown = []
    cursor = 0
    while cursor < wanted.frames:
        cancel.check()
        if accepted[cursor]:
            cursor += 1
            continue
        first = cursor
        cursor += 1
        while cursor < wanted.frames and not accepted[cursor]:
            cursor += 1
        unknown.append(
            SampleRange(
                SampleFramePosition(wanted.start + first),
                SampleFramePosition(wanted.start + cursor),
            )
        )
    requested_conflicts = tuple(
        SampleRange(max(interval.start, wanted.start), min(interval.end, wanted.end))
        for interval in (*conflicts, *ordering_conflicts)
        if interval.start < wanted.end and wanted.start < interval.end
    )
    return CandidatePortions(
        pcm=bytes(output),
        uncertain=tuple(
            sorted((*unknown, *requested_conflicts), key=lambda item: item.start)
        ),
        conflicting=tuple(conflicts),
        ordering_conflicts=tuple(ordering_conflicts),
    )


def _absolute(
    source: SampleRange, intervals: tuple[SampleRange, ...]
) -> tuple[SampleRange, ...]:
    return tuple(
        SampleRange(
            SampleFramePosition(source.start + interval.start),
            SampleFramePosition(source.start + interval.end),
        )
        for interval in intervals
    )


def _check_history(
    saved: SavedTrackAudio,
    prior: UnresolvedRead,
    cancel: CancellationToken,
    *,
    align: bool,
    prepare_candidate: bool,
    record_conflicts: Callable[[tuple[SampleRange, ...]], None],
    record_ordering_conflicts: Callable[[tuple[SampleRange, ...]], None],
) -> tuple[ConfirmedAudio, Reconstruction]:
    source = prior.source
    confirmed = ConfirmedAudio(source, saved.accepted_portions(source, cancel))
    anchor = None
    start = source.start - 588
    preceding = saved.accepted(SectorAddress(start // 588), SectorCount(1), cancel)
    if preceding is not None:
        anchor = Anchor(SampleFramePosition(start), preceding)
    if (
        not prior.position_disputed
        and anchor is not None
        and any(
            displaced_overlap(block, anchor, cancel) for block in prior.observations
        )
    ):
        prior = replace(prior, position_disputed=True)
        saved.failed(prior, cancel)
    align = align or prior.position_disputed
    candidates = [
        candidate
        for block in prior.observations
        if (
            candidate := align_read(
                block, source, anchor if align else None, 588, cancel
            )
        )
        is not None
    ]
    result = check_recovery(
        list(prior.observations),
        candidates,
        source,
        anchor,
        cancel,
        align_reads=align,
        inherited_reads=prior.inherited_reads,
        subdivision_reads=prior.subdivision_reads,
        rejected_originals=prior.rejected_originals,
        position_disputed=prior.position_disputed,
        prepare_candidate=prepare_candidate,
    )
    if result.anchor_conflict and not prior.position_disputed:
        prior = replace(prior, position_disputed=True)
        saved.failed(prior, CancellationToken())
    # Checkpoint both histories before changing accepted coverage. Synthesized
    # candidates never enter this update or any saved accepted-audio record.
    conflicts = _absolute(source, result.agreement.conflicting_ranges)
    ordering = _absolute(source, result.agreement.ordering_conflicts)
    if conflicts:
        record_conflicts(conflicts)
    if ordering:
        record_ordering_conflicts(ordering)
    try:
        changes = confirmed.update(result.agreement)
    except ConflictingAudio:
        saved.invalidate_accepted(source, CancellationToken())
        raise
    if changes.withdrawn:
        saved.failed(
            replace(prior, check_after_reads=len(prior.observations)),
            CancellationToken(),
        )
        saved.replace_confirmed(source, confirmed.portions, CancellationToken())
    return confirmed, result
