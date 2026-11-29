"""Refine original reads with frozen coordinate evidence and transactional maps."""

from array import array
from dataclasses import dataclass, replace

import numpy as np

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.models.units import FRAMES_PER_SECTOR, SampleRange

from .agreement import ReadAgreement
from .fragment_search import find_word_fragment
from .fragments import SYNC_WORDS, UNKNOWN, PairMapping, WordRead, map_from_fragment
from .mapping import combine_mappings
from .ordering_evidence import merge_ordering_conflicts
from .positions import offset_positions, word_positions
from .start_alignment import SEARCH_WORDS, StartAlignedReads, word_read

MAX_ANCHORS = 64
MAX_MAPPING_SEEDS = 4


@dataclass(frozen=True, slots=True)
class PlacedReads:
    reads: tuple[WordRead, ...]
    maps: list[PairMapping]
    unplaced_reads: int
    ordering_conflicts: tuple[tuple[int, int], ...] = ()


@dataclass(frozen=True, slots=True)
class ReferenceRead:
    """An aligned reference view and the complete original that contains it."""

    original: ReadBlock
    view: WordRead
    start_word: int


@dataclass(frozen=True, slots=True)
class ReadPlacement:
    read: WordRead
    mapping: PairMapping | None
    conflicting: bool = False
    ordering_conflicts: tuple[tuple[int, int], ...] = ()


def supported_fragments(
    start_aligned: StartAlignedReads,
    maps: list[PairMapping],
    total: int,
    required: int,
    cancel: CancellationToken,
) -> tuple[tuple[int, bytes], ...]:
    """Freeze coordinate keys from the initial maps and the full electorate."""
    reference = start_aligned.reads[0]
    last = reference.words - SYNC_WORDS
    step = max(
        SYNC_WORDS,
        ((last + MAX_ANCHORS - 3) // (MAX_ANCHORS - 2) + SYNC_WORDS - 1)
        // SYNC_WORDS
        * SYNC_WORDS,
    )
    candidates = dict.fromkeys(
        [start_aligned.wanted_word, *range(0, last + 1, step), last]
    )
    fragments = []
    for index in candidates:
        cancel.check()
        if index < 0 or index > last:
            continue
        key = reference.pcm[index * 2 : (index + SYNC_WORDS) * 2]
        support = 0
        for read, mapping in zip(start_aligned.reads, maps, strict=True):
            positions = mapping.positions[index : index + SYNC_WORDS]
            first = positions[0]
            if (
                first >= 0
                and first + SYNC_WORDS <= read.words
                and positions == word_positions(first, first + SYNC_WORDS)
                and not any(read.flags[first : first + SYNC_WORDS])
                and read.pcm[first * 2 : (first + SYNC_WORDS) * 2] == key
            ):
                support += 1
        if support >= required and support * 2 > total:
            fragments.append((index, key))
    return tuple(fragments)


def match_fragment(
    reference: ReferenceRead,
    observed: WordRead,
    index: int,
    key: bytes,
    cancel: CancellationToken,
) -> int | None:
    """Locate a supported coordinate reciprocally in complete original packets.

    Nearby matches retain the ordinary clean-word address window. Its inverse is
    centered on the incoming occurrence, so both directions express the same
    coordinate constraint. Whole-packet search requires raw uniqueness on both
    sides before checking the incoming C2 flags. Cropping never hides a repeat.
    """
    incoming_start = observed.read_start * FRAMES_PER_SECTOR * 2
    nominal = reference.start_word + index - incoming_start
    position = find_word_fragment(
        observed.pcm,
        key,
        cancel,
        start=nominal - SEARCH_WORDS,
        stop=nominal + SEARCH_WORDS + 1,
        flags=observed.flags,
    )
    expected = reference.view.word_offset + index
    if position is not None:
        reverse = (
            incoming_start
            + position
            - reference.start_word
            + reference.view.word_offset
        )
        original_position = find_word_fragment(
            reference.original.pcm,
            key,
            cancel,
            start=reverse - SEARCH_WORDS,
            stop=reverse + SEARCH_WORDS + 1,
        )
        return position if original_position == expected else None

    if find_word_fragment(reference.original.pcm, key, cancel) != expected:
        return None
    position = find_word_fragment(observed.pcm, key, cancel)
    if position is None or any(observed.flags[position : position + len(key) // 2]):
        return None
    return position


def _agrees(mapping: PairMapping, index: int, position: int) -> bool:
    known = mapping.positions[index : index + SYNC_WORDS]
    expected = range(position, position + SYNC_WORDS)
    return all(old in (UNKNOWN, new) for old, new in zip(known, expected, strict=True))


def refine_read(
    block: ReadBlock,
    reference: ReferenceRead,
    fragments: tuple[tuple[int, bytes], ...],
    cancel: CancellationToken,
    *,
    existing: PairMapping | None = None,
) -> ReadPlacement:
    """Build one refinement, or reject it without committing a partial map."""
    observed = word_read(block, 0)
    current = existing
    conflicts: tuple[tuple[int, int], ...] = ()
    searched = bytearray(reference.view.words)
    seeds = 0
    failed = False

    for index, key in fragments:
        cancel.check()
        position = match_fragment(reference, observed, index, key, cancel)
        if position is None:
            continue
        if current is not None and not _agrees(current, index, position):
            failed = True
            break
        # Every later fragment still checks the accumulated map after the seed
        # limit. Existing coordinates do not mean this search explored them:
        # a known seed can reach an unknown region beyond the first seed's map.
        if seeds and (
            seeds == MAX_MAPPING_SEEDS or all(searched[index : index + SYNC_WORDS])
        ):
            continue

        addition = map_from_fragment(reference.view, observed, index, position, cancel)
        conflicts = merge_ordering_conflicts(conflicts, addition.ordering_conflicts)
        seeds += 1
        combined = combine_mappings(
            current, addition, cancel, source_words=observed.words
        )
        if combined is None:
            failed = True
            break
        current = combined
        positions = np.frombuffer(addition.positions, dtype=np.intc)
        visited = np.frombuffer(searched, dtype=np.uint8)
        np.bitwise_or(visited, positions != UNKNOWN, out=visited)

    if failed:
        return ReadPlacement(
            observed,
            None,
            conflicting=True,
            ordering_conflicts=merge_ordering_conflicts(
                conflicts, ((0, reference.view.words),)
            ),
        )
    if not seeds or current is None:
        return ReadPlacement(observed, None, ordering_conflicts=conflicts)
    if existing is not None and (
        current.positions == existing.positions
        and current.insertions == existing.insertions
        and current.discontinuities == existing.discontinuities
    ):
        return ReadPlacement(observed, None, ordering_conflicts=conflicts)
    return ReadPlacement(observed, current, ordering_conflicts=conflicts)


def _original_coordinates(
    mapping: PairMapping, read: WordRead, cancel: CancellationToken
) -> PairMapping:
    """Translate a cropped view once, before combining original-word evidence."""
    return replace(
        mapping,
        positions=offset_positions(mapping.positions, read.word_offset, cancel),
        insertions={
            boundary: (position + read.word_offset, count)
            for boundary, (position, count) in mapping.insertions.items()
        },
    )


def confirmed_fragments(
    placed: PlacedReads,
    origins: list[array[int]],
    first_word: int,
    agreement: ReadAgreement,
    total: int,
    required: int,
    cancel: CancellationToken,
) -> tuple[tuple[int, bytes], ...]:
    """Freeze supported keys whose original words are contiguous accepted audio.

    Reference indices and ordered output indices differ across sample slips.
    A mapped fragment alone cannot establish another original's coordinates.
    """
    aligned = StartAlignedReads(placed.reads, first_word, placed.unplaced_reads)
    candidates = supported_fragments(aligned, placed.maps, total, required, cancel)
    if not candidates or not agreement.confirmed:
        return ()

    output_positions: dict[int, int | None] = {}
    for index, word in enumerate(origins[0]):
        if index % 1024 == 0:
            cancel.check()
        if word >= 0:
            output_positions[word] = index if word not in output_positions else None

    result = []
    for index, key in candidates:
        cancel.check()
        output = output_positions.get(index)
        if output is None or origins[0][output : output + SYNC_WORDS] != word_positions(
            index, index + SYNC_WORDS
        ):
            continue
        if any(
            first_word + span.start * 2 < output + SYNC_WORDS
            and output < first_word + span.end * 2
            for span in agreement.ordering_conflicts
        ):
            continue
        for part in agreement.confirmed:
            first = first_word + part.start * 2
            end = first + part.frames * 2
            if first <= output and output + SYNC_WORDS <= end:
                offset = (output - first) * 2
                if part.pcm[offset : offset + len(key)] == key:
                    result.append((index, key))
                break
    return tuple(result)


def place_remaining_reads(
    blocks: list[ReadBlock],
    placed: PlacedReads,
    start_word: int,
    fragments: tuple[tuple[int, bytes], ...],
    cancel: CancellationToken,
) -> PlacedReads | None:
    """Place previously unplaced originals against immutable donor mappings.

    None withdraws this whole admission transaction: a key contradicts an earlier
    donor. A conflicting unplaced original is simply refused; it has supplied no
    key evidence. New originals never support keys in this call.
    """
    originals = {block.acquisition_id: block for block in blocks}
    reference = ReferenceRead(
        original=originals[placed.reads[0].acquisition_id],
        view=placed.reads[0],
        start_word=start_word,
    )
    for read, mapping in zip(placed.reads, placed.maps, strict=True):
        observed = word_read(originals[read.acquisition_id], 0)
        for index, key in fragments:
            cancel.check()
            position = match_fragment(reference, observed, index, key, cancel)
            if position is None:
                continue
            known = mapping.positions[index : index + SYNC_WORDS]
            expected = range(position, position + SYNC_WORDS)
            if any(
                old != UNKNOWN and (old < 0 or old + read.word_offset != new)
                for old, new in zip(known, expected, strict=True)
            ):
                return None

    reads = list(placed.reads)
    maps = list(placed.maps)
    admitted = {read.acquisition_id for read in reads}
    conflicts = placed.ordering_conflicts
    for block in blocks:
        cancel.check()
        if block.acquisition_id in admitted:
            continue
        result = refine_read(block, reference, fragments, cancel)
        conflicts = merge_ordering_conflicts(conflicts, result.ordering_conflicts)
        if result.mapping is not None:
            reads.append(result.read)
            maps.append(result.mapping)
    return PlacedReads(tuple(reads), maps, len(blocks) - len(reads), conflicts)


def place_fragments(
    blocks: list[ReadBlock],
    start_aligned: StartAlignedReads,
    maps: list[PairMapping],
    wanted: SampleRange,
    required: int,
    cancel: CancellationToken,
    *,
    bridge_maps: list[PairMapping],
) -> PlacedReads:
    """Refine each original against one frozen set of independently supported keys."""
    conflicts = merge_ordering_conflicts(
        *(mapping.ordering_conflicts for mapping in (*maps, *bridge_maps))
    )
    if not start_aligned.unplaced_reads and not any(
        UNKNOWN in mapping.positions for mapping in maps
    ):
        return PlacedReads(start_aligned.reads, bridge_maps, 0, conflicts)

    fragments = supported_fragments(start_aligned, maps, len(blocks), required, cancel)
    originals = {block.acquisition_id: block for block in blocks}
    view = start_aligned.reads[0]
    reference = ReferenceRead(
        original=originals[view.acquisition_id],
        view=view,
        start_word=int(wanted.start) * 2 - start_aligned.wanted_word,
    )
    reads = list(start_aligned.reads)
    result_maps = list(bridge_maps)
    admitted: dict[int | None, int] = {
        read.acquisition_id: index for index, read in enumerate(reads)
    }

    for block in blocks:
        cancel.check()
        index = admitted.get(block.acquisition_id)
        if index is not None and UNKNOWN not in maps[index].positions:
            continue
        existing = None
        if index is not None:
            existing = _original_coordinates(bridge_maps[index], reads[index], cancel)
        placed = refine_read(block, reference, fragments, cancel, existing=existing)
        conflicts = merge_ordering_conflicts(
            conflicts,
            placed.ordering_conflicts,
            placed.mapping.ordering_conflicts if placed.mapping is not None else (),
        )
        if placed.conflicting:
            if index is not None:
                result_maps[index] = maps[index]
            continue
        if placed.mapping is None:
            continue
        if index is None:
            reads.append(placed.read)
            result_maps.append(placed.mapping)
        else:
            reads[index] = placed.read
            result_maps[index] = placed.mapping
    return PlacedReads(tuple(reads), result_maps, len(blocks) - len(reads), conflicts)
