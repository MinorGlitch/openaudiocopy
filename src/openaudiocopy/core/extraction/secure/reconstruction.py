"""Coordinate bounded reconstruction from fresh original observations."""

from array import array
from collections import Counter
from dataclasses import dataclass, replace

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.models.recovery import ReconstructedSpan
from openaudiocopy.core.models.units import (
    FRAMES_PER_SECTOR,
    SampleFramePosition,
    SampleRange,
)

from .agreement import ReadAgreement
from .alignment import Anchor
from .anchor_evidence import competing_anchor_reads
from .bridges import extend_bridges, ordered_reference_prefix, prepare_bridges
from .candidate_words import WordCandidates, word_candidates
from .confidence import required_support
from .fragments import PairMapping, WordRead, map_read
from .frame_sources import needs_following_context, select_frames
from .ordering_evidence import frame_ordering_conflicts, merge_ordering_conflicts
from .placement import (
    PlacedReads,
    confirmed_fragments,
    place_fragments,
    place_remaining_reads,
    supported_fragments,
)
from .positions import word_positions
from .read_positions import (
    OrderedReadPositions,
    capture_positions,
    reconcile_positions,
)
from .start_alignment import SEARCH_WORDS, StartAlignedReads, align_starts, word_read
from .templates import (
    preserves_and_extends,
    rank_alternate_templates,
    rank_focused_templates,
)
from .word_order import order_words


@dataclass(frozen=True, slots=True)
class Reconstruction:
    ordering_required: bool
    agreement: ReadAgreement
    sources: tuple[ReconstructedSpan, ...] = ()
    needs_following_context: bool = False
    candidate: WordCandidates | None = None
    anchor_conflict: bool = False


def unresolved_anchor(wanted: SampleRange) -> Reconstruction:
    span = SampleRange(SampleFramePosition(0), SampleFramePosition(wanted.frames))
    return Reconstruction(
        ordering_required=True,
        agreement=ReadAgreement(None, (span,), ordering_conflicts=(span,)),
        anchor_conflict=True,
    )


@dataclass(frozen=True, slots=True)
class _Attempt:
    result: Reconstruction
    positions: OrderedReadPositions | None = None
    placed: PlacedReads | None = None
    first_word: int = 0


@dataclass(frozen=True, slots=True)
class _OrderedPlacement:
    placed: PlacedReads
    word_count: int
    origins: list[array[int]]
    agreement: ReadAgreement
    sources: tuple[ReconstructedSpan, ...]


def _order_placement(
    placed: PlacedReads,
    first_word: int,
    wanted: SampleRange,
    required: int,
    cancel: CancellationToken,
    *,
    output_conflicts: tuple[SampleRange, ...] = (),
) -> _OrderedPlacement:
    conflicts = merge_ordering_conflicts(
        placed.ordering_conflicts,
        *(mapping.ordering_conflicts for mapping in placed.maps),
    )
    word_count, origins = order_words(
        placed.reads,
        placed.maps,
        first_word + wanted.frames * 2,
        required,
        cancel,
        unplaced_reads=placed.unplaced_reads,
        ordering_conflicts=conflicts,
        output_conflicts=tuple(
            (first_word + span.start * 2, first_word + span.end * 2)
            for span in output_conflicts
        ),
    )
    ordering_conflicts = frame_ordering_conflicts(
        origins[0], conflicts, first_word, wanted, cancel
    )
    ordering_conflicts = tuple(
        SampleRange(SampleFramePosition(first), SampleFramePosition(last))
        for first, last in merge_ordering_conflicts(
            tuple((span.start, span.end) for span in ordering_conflicts),
            tuple((span.start, span.end) for span in output_conflicts),
        )
    )
    agreement, sources = select_frames(
        word_count,
        origins,
        placed.reads,
        first_word,
        wanted,
        required,
        cancel,
        unplaced_reads=placed.unplaced_reads,
        ordering_conflicts=ordering_conflicts,
    )
    return _OrderedPlacement(placed, word_count, origins, agreement, sources)


def _place_from_confirmed(
    blocks: list[ReadBlock],
    baseline: _OrderedPlacement,
    first_word: int,
    wanted: SampleRange,
    required: int,
    initial_fragments: tuple[tuple[int, bytes], ...],
    cancel: CancellationToken,
) -> _OrderedPlacement:
    """Admit remaining originals through a finite, frozen sequence of proofs.

    Donor mappings never change. New keys require already accepted, ordered audio
    and the full original electorate. Every generation admits a new original;
    neither output PCM nor repeated file views become additional observations.
    A later contradiction withdraws all dependent admissions, including the last
    generation when no unplaced original remains.
    """
    current = baseline
    fragments = dict(initial_fragments)

    def rollback(failed: _OrderedPlacement) -> _OrderedPlacement:
        conflicts = merge_ordering_conflicts(
            failed.placed.ordering_conflicts,
            baseline.placed.ordering_conflicts,
            ((0, baseline.placed.reads[0].words),),
        )
        reassessed = _order_placement(
            replace(baseline.placed, ordering_conflicts=conflicts),
            first_word,
            wanted,
            required,
            cancel,
            output_conflicts=failed.agreement.ordering_conflicts,
        )
        return replace(
            reassessed,
            agreement=reassessed.agreement.retaining_conflicts(failed.agreement),
        )

    while True:
        cancel.check()
        keys = confirmed_fragments(
            current.placed,
            current.origins,
            first_word,
            current.agreement,
            len(blocks),
            required,
            cancel,
        )
        if not any(index not in fragments for index, _ in keys):
            return current
        fragments.update(keys)
        placed = place_remaining_reads(
            blocks,
            current.placed,
            int(wanted.start) * 2 - first_word,
            tuple(fragments.items()),
            cancel,
        )
        if placed is None:
            return rollback(current)
        if len(placed.reads) == len(current.placed.reads):
            assessed = _order_placement(
                placed,
                first_word,
                wanted,
                required,
                cancel,
                output_conflicts=current.agreement.ordering_conflicts,
            )
            return replace(
                assessed,
                agreement=assessed.agreement.retaining_conflicts(current.agreement),
            )

        assessed = _order_placement(
            placed,
            first_word,
            wanted,
            required,
            cancel,
            output_conflicts=current.agreement.ordering_conflicts,
        )
        assessed = replace(
            assessed,
            agreement=assessed.agreement.retaining_conflicts(current.agreement),
        )
        if (
            assessed.agreement.confirmed != current.agreement.confirmed
            and not preserves_and_extends(current.agreement, assessed.agreement, cancel)
        ):
            return rollback(assessed)
        current = assessed


def _constant_window(block: ReadBlock, wanted: SampleRange) -> tuple[int, int] | None:
    start = (wanted.start - block.start * FRAMES_PER_SECTOR) * 4
    end = start + wanted.frames * 4
    if start < 0 or end > len(block.pcm):
        return None
    return max(0, start - SEARCH_WORDS * 2), min(len(block.pcm), end + SEARCH_WORDS * 2)


def _constant_interval(
    blocks: list[ReadBlock],
    wanted: SampleRange,
    cancel: CancellationToken,
) -> bool:
    """Preserve positional voting when every guarded stereo window agrees.

    This existing case still needs the ordinary aligned whole-frame voter and
    its C2 checks. It cannot accept a subset with unknown word placement.
    """
    if not blocks:
        return False
    frame: bytes | None = None
    for block in blocks:
        cancel.check()
        window = _constant_window(block, wanted)
        if window is None:
            return False
        first, last = window
        context = block.pcm[first:last]
        if not context:
            return False
        if frame is None:
            frame = context[:4]
        if context != frame * (len(context) // 4):
            return False
    return True


def _constant_agreement(
    blocks: list[ReadBlock],
    wanted: SampleRange,
    required: int,
    cancel: CancellationToken,
    nominal_reads_from: int = 0,
    unplaced_starts: frozenset[int] = frozenset(),
    ordering_conflicts: tuple[SampleRange, ...] = (),
) -> ReadAgreement | None:
    """Confirm constant audio despite missing coordinates in damaged observations.

    A clean window must have the same sample at every possible word placement,
    including either stereo channel phase. Nonconstant and C2-warned windows
    remain in the majority threshold as unplaced reads. They cannot select PCM.
    """
    counts: Counter[bytes] = Counter()
    for block in blocks[nominal_reads_from:]:
        cancel.check()
        if block.acquisition_id in unplaced_starts:
            continue
        window = _constant_window(block, wanted)
        if window is None:
            continue
        first, last = window
        context = block.pcm[first:last]
        if not context:
            continue
        if block.c2_masks is not None and any(block.c2_masks[first // 4 : last // 4]):
            continue

        word = context[:2]
        if context == word * (len(context) // 2):
            counts[word] += 1

    if not counts:
        return None
    word, count = counts.most_common(1)[0]
    if count < required_support(
        count, len(blocks), required, ordering_conflict=bool(ordering_conflicts)
    ):
        return None

    conflicts = ()
    if len(counts) > 1:
        conflicts = (
            SampleRange(SampleFramePosition(0), SampleFramePosition(wanted.frames)),
        )
    return ReadAgreement(
        word * (wanted.frames * 2),
        (),
        conflicting_ranges=conflicts,
        ordering_conflicts=ordering_conflicts,
    )


def reconstruct(
    blocks: list[ReadBlock],
    wanted: SampleRange,
    anchor: Anchor | None,
    required: int,
    cancel: CancellationToken,
    *,
    nominal_reads_from: int = 0,
    unplaced_starts: frozenset[int] = frozenset(),
    prepare_candidate: bool = False,
    output_conflicts: tuple[SampleRange, ...] = (),
) -> Reconstruction:
    if type(nominal_reads_from) is not int or not (
        0 <= nominal_reads_from <= len(blocks)
    ):
        raise ValueError("Invalid nominal read boundary")

    if anchor is not None and competing_anchor_reads(blocks, anchor, required, cancel):
        return unresolved_anchor(wanted)

    unresolved = ReadAgreement(
        None,
        (SampleRange(SampleFramePosition(0), SampleFramePosition(wanted.frames)),),
        ordering_conflicts=output_conflicts,
    )

    # An inherited suffix may have slipped into a different constant passage,
    # or by one word, swapping constant left/right values. Its contents cannot
    # establish the child's new position even when both channels are identical.
    if (
        not nominal_reads_from
        and not unplaced_starts
        and _constant_interval(blocks, wanted, cancel)
    ):
        return Reconstruction(False, unresolved)

    constant = _constant_agreement(
        blocks,
        wanted,
        required,
        cancel,
        nominal_reads_from,
        unplaced_starts,
        output_conflicts,
    )
    if constant is not None:
        return Reconstruction(True, constant)

    start_aligned = align_starts(
        blocks,
        wanted,
        anchor,
        required,
        cancel,
        nominal_reads_from=nominal_reads_from,
        unplaced_starts=unplaced_starts,
    )
    if start_aligned is None:
        # Failure to align the start must not hide internal sample slips
        # and let the ordinary positional voter accept a shifted suffix.
        return Reconstruction(True, unresolved)

    baseline = _reconstruct_aligned(
        blocks,
        wanted,
        start_aligned,
        required,
        cancel,
        # Inherited reads cannot fall back to nominal comparison. Their starts
        # have just been placed by an anchor or a sufficient new-read majority;
        # evaluate those established coordinates even when no slip was needed.
        confirm_positioned=bool(unplaced_starts) or bool(nominal_reads_from),
        prepare_candidate=prepare_candidate,
    )
    conflicts = baseline.result.agreement.retaining_ordering_conflicts(
        unresolved
    ).ordering_conflicts
    baseline = _recheck_attempt(
        baseline,
        conflicts,
        blocks,
        wanted,
        required,
        cancel,
        prepare_candidate=prepare_candidate,
    )
    if (
        not baseline.result.ordering_required
        or baseline.result.agreement.pcm is not None
    ):
        return baseline.result

    end_word = start_aligned.wanted_word + wanted.frames * 2
    templates = rank_alternate_templates(
        start_aligned.reads, end_word, len(blocks), required, cancel
    )
    if not templates:
        return baseline.result

    best = _try_template(
        templates[0],
        baseline,
        blocks,
        wanted,
        start_aligned,
        required,
        cancel,
        prepare_candidate=prepare_candidate,
    )
    del baseline
    if best.result.agreement.pcm is not None:
        return best.result

    # Every distinct original gets at most one attempt. Useful coordinate paths
    # can rank below two broadly similar packets, especially with different C2
    # damage patterns. Reuse no rendered PCM as a template or an extra vote.
    remaining = list(templates[1:])
    while remaining:
        cancel.check()
        missing = best.result.agreement.unresolved
        ranked = rank_focused_templates(
            tuple(remaining),
            start_aligned.reads,
            start_aligned.wanted_word,
            missing,
            len(blocks),
            required,
            cancel,
        )
        if not ranked:
            break

        # The scores use the original reads and the missing ranges. A new
        # agreement can change that ranking. Scores are keyed by acquisition,
        # so removing one of several templates with the same ID can also change it.
        for template in ranked:
            cancel.check()
            remaining.remove(template)
            best = _try_template(
                template,
                best,
                blocks,
                wanted,
                start_aligned,
                required,
                cancel,
                prepare_candidate=prepare_candidate,
            )
            if best.result.agreement.pcm is not None:
                return best.result
            if best.result.agreement.unresolved != missing or any(
                other.acquisition_id == template.acquisition_id for other in remaining
            ):
                break
    return best.result


def _recheck_attempt(
    attempt: _Attempt,
    conflicts: tuple[SampleRange, ...],
    blocks: list[ReadBlock],
    wanted: SampleRange,
    required: int,
    cancel: CancellationToken,
    *,
    prepare_candidate: bool,
) -> _Attempt:
    """Reassess original maps when another path reveals ordering uncertainty."""
    if conflicts == attempt.result.agreement.ordering_conflicts:
        return attempt
    if attempt.placed is None:
        # Nominal comparison has not selected any PCM yet. Its caller applies
        # these warnings to the ordinary addressed-frame vote.
        assert not attempt.result.agreement.confirmed
        return replace(
            attempt,
            result=replace(
                attempt.result,
                agreement=replace(
                    attempt.result.agreement, ordering_conflicts=conflicts
                ),
            ),
        )
    ordered = _order_placement(
        attempt.placed,
        attempt.first_word,
        wanted,
        required,
        cancel,
        output_conflicts=conflicts,
    )
    result = _finish_attempt(
        ordered,
        blocks,
        wanted,
        attempt.first_word,
        required,
        cancel,
        prepare_candidate=prepare_candidate,
    )
    return replace(
        result,
        result=replace(
            result.result,
            agreement=result.result.agreement.retaining_conflicts(
                attempt.result.agreement
            ),
        ),
    )


def _try_template(
    template: WordRead,
    best: _Attempt,
    blocks: list[ReadBlock],
    wanted: SampleRange,
    start_aligned: StartAlignedReads,
    required: int,
    cancel: CancellationToken,
    *,
    prepare_candidate: bool = False,
) -> _Attempt:
    alternate_reads = (
        template,
        *(read for read in start_aligned.reads if read is not template),
    )
    alternative = _reconstruct_aligned(
        blocks,
        wanted,
        replace(start_aligned, reads=alternate_reads),
        required,
        cancel,
        confirm_positioned=True,
        prepare_candidate=prepare_candidate,
    )
    conflicts = best.result.agreement.retaining_ordering_conflicts(
        alternative.result.agreement
    ).ordering_conflicts
    while True:
        best = _recheck_attempt(
            best,
            conflicts,
            blocks,
            wanted,
            required,
            cancel,
            prepare_candidate=prepare_candidate,
        )
        alternative = _recheck_attempt(
            alternative,
            conflicts,
            blocks,
            wanted,
            required,
            cancel,
            prepare_candidate=prepare_candidate,
        )
        combined = best.result.agreement.retaining_ordering_conflicts(
            alternative.result.agreement
        ).ordering_conflicts
        if combined == conflicts:
            break
        # A shortened ordering can widen a projected warning. Each iteration
        # only adds covered output positions, with the original maps frozen.
        conflicts = combined
    selected = best
    if preserves_and_extends(
        best.result.agreement, alternative.result.agreement, cancel
    ):
        selected = replace(
            alternative,
            result=replace(
                alternative.result,
                agreement=alternative.result.agreement.retaining_conflicts(
                    best.result.agreement
                ),
            ),
        )
    elif best.result.agreement.confirmed == alternative.result.agreement.confirmed:
        selected = replace(
            best,
            result=replace(
                best.result,
                agreement=best.result.agreement.retaining_conflicts(
                    alternative.result.agreement
                ),
            ),
        )

    selected = replace(
        selected,
        result=replace(
            selected.result,
            agreement=selected.result.agreement.retaining_ordering_conflicts(
                best.result.agreement
            ).retaining_ordering_conflicts(alternative.result.agreement),
        ),
    )

    if best.positions is not None and alternative.positions is not None:
        reconciled = reconcile_positions(
            best.positions,
            alternative.positions,
            blocks,
            wanted,
            required,
            cancel,
            ordering_conflicts=conflicts,
        )
        if reconciled is not None:
            agreement, sources, positions = reconciled
            extends = preserves_and_extends(
                selected.result.agreement, agreement, cancel
            )
            same = agreement.confirmed == selected.result.agreement.confirmed
            if extends or same:
                agreement = agreement.retaining_conflicts(selected.result.agreement)
                original_reads = tuple(word_read(block, 0) for block in blocks)
                ordered_reads = tuple(
                    sorted(original_reads, key=lambda read: -read.words)
                )
                maps = [
                    PairMapping(positions.rows[read.acquisition_id], {}, 0)
                    for read in ordered_reads
                ]
                placed = PlacedReads(ordered_reads, maps, 0)
                context = needs_following_context(
                    agreement,
                    [positions.rows[read.acquisition_id] for read in original_reads],
                    original_reads,
                    positions.first_word,
                    wanted,
                    blocks,
                    required,
                    cancel,
                )
                candidate = selected.result.candidate
                if prepare_candidate and agreement.pcm is None:
                    word_count, origins = order_words(
                        ordered_reads, maps, positions.word_count, required, cancel
                    )
                    candidate = word_candidates(
                        word_count,
                        origins,
                        ordered_reads,
                        positions.first_word,
                        wanted,
                        cancel,
                    )
                if extends:
                    return _Attempt(
                        Reconstruction(
                            True,
                            agreement,
                            sources,
                            context,
                            candidate,
                        ),
                        positions,
                        placed,
                        positions.first_word,
                    )
                # Extra original positions may become useful with the final
                # independent template. They never seed that template's mapper.
                return _Attempt(
                    replace(
                        selected.result,
                        agreement=agreement,
                        sources=sources,
                        needs_following_context=context,
                        candidate=candidate,
                    ),
                    positions,
                    placed,
                    positions.first_word,
                )
    return selected


def _reconstruct_aligned(
    blocks: list[ReadBlock],
    wanted: SampleRange,
    start_aligned: StartAlignedReads,
    required: int,
    cancel: CancellationToken,
    *,
    confirm_positioned: bool,
    prepare_candidate: bool = False,
) -> _Attempt:
    reads = start_aligned.reads
    maps = [PairMapping(word_positions(0, reads[0].words), {}, 0)]
    maps.extend(map_read(reads[0], read, cancel) for read in reads[1:])
    ordering_conflicts = merge_ordering_conflicts(
        *(mapping.ordering_conflicts for mapping in maps)
    )

    bridges = prepare_bridges(reads, maps, cancel)
    placed = place_fragments(
        blocks,
        start_aligned,
        maps,
        wanted,
        required,
        cancel,
        bridge_maps=bridges.maps,
    )
    ordering_conflicts = merge_ordering_conflicts(
        ordering_conflicts, bridges.ordering_conflicts, placed.ordering_conflicts
    )
    if bridges.pairs:
        prefix = ordered_reference_prefix(
            placed.reads, placed.maps, required, placed.unplaced_reads, cancel
        )
        refined = extend_bridges(bridges, prefix, cancel)
        if refined is not bridges.maps:
            placed = place_fragments(
                blocks,
                start_aligned,
                maps,
                wanted,
                required,
                cancel,
                bridge_maps=refined,
            )
    maps_before_placement = maps
    reads, maps = placed.reads, placed.maps
    ordering_conflicts = merge_ordering_conflicts(
        ordering_conflicts,
        placed.ordering_conflicts,
        *(mapping.ordering_conflicts for mapping in bridges.maps),
        *(mapping.ordering_conflicts for mapping in maps),
    )

    coordinate = int(wanted.start) * 2 - start_aligned.wanted_word
    ordering_required = (
        start_aligned.unplaced_reads > 0
        or any(mapping.discontinuities or mapping.ambiguous for mapping in maps)
        or any(
            read.read_start * FRAMES_PER_SECTOR * 2 + read.word_offset != coordinate
            for read in reads
        )
    )
    if not ordering_required and not confirm_positioned:
        unresolved = ReadAgreement(
            None,
            (SampleRange(SampleFramePosition(0), SampleFramePosition(wanted.frames)),),
            ordering_conflicts=frame_ordering_conflicts(
                word_positions(0, start_aligned.wanted_word + wanted.frames * 2),
                ordering_conflicts,
                start_aligned.wanted_word,
                wanted,
                cancel,
            ),
        )
        candidate = None
        if prepare_candidate:
            end = start_aligned.wanted_word + wanted.frames * 2
            word_count, origins = order_words(
                reads,
                maps,
                end,
                required,
                cancel,
                unplaced_reads=placed.unplaced_reads,
            )
            candidate = word_candidates(
                word_count,
                origins,
                reads,
                start_aligned.wanted_word,
                wanted,
                cancel,
            )
        return _Attempt(Reconstruction(False, unresolved, candidate=candidate))

    # A second template may place every word directly. It still needs the same
    # ordering and whole-frame checks before replacing the earlier result.
    end = start_aligned.wanted_word + wanted.frames * 2
    placed = replace(placed, ordering_conflicts=ordering_conflicts)
    ordered = _order_placement(
        placed, start_aligned.wanted_word, wanted, required, cancel
    )
    if (
        placed.unplaced_reads
        and ordered.agreement.confirmed
        and ordered.agreement.pcm is None
    ):
        initial_fragments = supported_fragments(
            start_aligned,
            maps_before_placement,
            len(blocks),
            required,
            cancel,
        )
        ordered = _place_from_confirmed(
            blocks,
            ordered,
            start_aligned.wanted_word,
            wanted,
            required,
            initial_fragments,
            cancel,
        )
    return _finish_attempt(
        ordered,
        blocks,
        wanted,
        start_aligned.wanted_word,
        required,
        cancel,
        prepare_candidate=prepare_candidate,
    )


def _finish_attempt(
    ordered: _OrderedPlacement,
    blocks: list[ReadBlock],
    wanted: SampleRange,
    first_word: int,
    required: int,
    cancel: CancellationToken,
    *,
    prepare_candidate: bool,
) -> _Attempt:
    """Keep the original maps needed to reassess later ordering evidence."""
    placed = ordered.placed
    reads, maps = placed.reads, placed.maps
    word_count, origins = ordered.word_count, ordered.origins
    agreement, sources = ordered.agreement, ordered.sources
    end = first_word + wanted.frames * 2
    positions = None
    if agreement.pcm is None:
        positions = capture_positions(
            blocks,
            reads,
            maps,
            word_count=word_count,
            origins=origins,
            first_word=first_word,
            end_word=end,
            cancel=cancel,
        )
    context = needs_following_context(
        agreement,
        origins,
        reads,
        first_word,
        wanted,
        blocks,
        required,
        cancel,
    )
    candidate = None
    if prepare_candidate and agreement.pcm is None:
        candidate = word_candidates(
            word_count,
            origins,
            reads,
            first_word,
            wanted,
            cancel,
        )
    return _Attempt(
        result=Reconstruction(True, agreement, sources, context, candidate),
        positions=positions,
        placed=placed,
        first_word=first_word,
    )
