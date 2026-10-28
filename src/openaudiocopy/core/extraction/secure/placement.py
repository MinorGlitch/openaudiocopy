"""Place surviving original fragments when a read's initial overlap is unusable."""

from array import array
from dataclasses import dataclass

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.models.units import FRAMES_PER_SECTOR, SampleRange

from .fragments import SYNC_WORDS, UNKNOWN, PairMapping, WordRead, map_from_fragment
from .roots import RootedReads, locate_fragment, word_read

MAX_ANCHORS = 64
MAX_MAPPING_SEEDS = 4


@dataclass(frozen=True, slots=True)
class PlacedReads:
    reads: tuple[WordRead, ...]
    maps: list[PairMapping]
    unplaced_reads: int


def _anchors(
    rooted: RootedReads,
    maps: list[PairMapping],
    total: int,
    required: int,
    cancel: CancellationToken,
) -> list[tuple[int, bytes]]:
    reference = rooted.reads[0]
    last = reference.words - SYNC_WORDS
    step = max(
        SYNC_WORDS,
        ((last + MAX_ANCHORS - 3) // (MAX_ANCHORS - 2) + SYNC_WORDS - 1)
        // SYNC_WORDS
        * SYNC_WORDS,
    )
    candidates = dict.fromkeys([rooted.wanted_word, *range(0, last + 1, step), last])
    anchors: list[tuple[int, bytes]] = []

    for index in candidates:
        cancel.check()

        if index < 0 or index > last:
            continue

        key = reference.pcm[index * 2 : (index + SYNC_WORDS) * 2]
        support = 0

        for read, mapping in zip(rooted.reads, maps, strict=True):
            positions = mapping.positions[index : index + SYNC_WORDS]
            first = positions[0]

            if (
                first >= 0
                and positions == array("i", range(first, first + SYNC_WORDS))
                and not any(read.flags[first : first + SYNC_WORDS])
                and read.pcm[first * 2 : (first + SYNC_WORDS) * 2] == key
            ):
                support += 1

        # Unplaced reads remain in the threshold for establishing a coordinate.
        # Later admissions never bootstrap additional anchors in this round.
        if support >= required and support * 2 > total:
            anchors.append((index, key))

    return anchors


def _merge(
    left: PairMapping, right: PairMapping, cancel: CancellationToken
) -> PairMapping | None:
    positions = array("i", left.positions)

    for index, position in enumerate(right.positions):
        if index % 1024 == 0:
            cancel.check()

        if positions[index] == UNKNOWN:
            positions[index] = position
        elif position != UNKNOWN and positions[index] != position:
            return None

    insertions = dict(left.insertions)

    for boundary, insertion in right.insertions.items():
        if boundary in insertions and insertions[boundary] != insertion:
            return None

        insertions[boundary] = insertion

    return PairMapping(
        positions,
        insertions,
        max(left.discontinuities, right.discontinuities),
        left.ambiguous or right.ambiguous,
    )


def _place(
    block: ReadBlock,
    reference: WordRead,
    coordinate: int,
    anchors: list[tuple[int, bytes]],
    cancel: CancellationToken,
) -> tuple[WordRead, PairMapping] | None:
    observed = word_read(block, 0)
    mapping: PairMapping | None = None
    seeds = 0

    for index, key in anchors:
        cancel.check()
        nominal = coordinate + index - block.start * FRAMES_PER_SECTOR * 2
        position = locate_fragment(block, key, nominal, cancel)
        if position is None:
            continue

        if mapping is not None:
            known = mapping.positions[index : index + SYNC_WORDS]
            expected = array("i", range(position, position + SYNC_WORDS))
            if any(
                old != UNKNOWN and old != new
                for old, new in zip(known, expected, strict=True)
            ):
                return None

            if UNKNOWN not in known or seeds == MAX_MAPPING_SEEDS:
                continue

        candidate = map_from_fragment(reference, observed, index, position, cancel)
        seeds += 1
        mapping = candidate if mapping is None else _merge(mapping, candidate, cancel)
        if mapping is None:
            return None

    return None if mapping is None else (observed, mapping)


def place_remaining(
    blocks: list[ReadBlock],
    rooted: RootedReads,
    maps: list[PairMapping],
    wanted: SampleRange,
    required: int,
    cancel: CancellationToken,
) -> PlacedReads:
    if not rooted.unplaced_reads:
        return PlacedReads(rooted.reads, maps, 0)

    anchors = _anchors(rooted, maps, len(blocks), required, cancel)
    reads = list(rooted.reads)
    result_maps = list(maps)
    admitted = {read.acquisition_id for read in reads}
    coordinate = int(wanted.start) * 2 - rooted.wanted_word

    for block in blocks:
        if block.acquisition_id in admitted:
            continue

        placed = _place(block, reads[0], coordinate, anchors, cancel)

        if placed is not None:
            read, mapping = placed
            reads.append(read)
            result_maps.append(mapping)

    return PlacedReads(tuple(reads), result_maps, len(blocks) - len(reads))
