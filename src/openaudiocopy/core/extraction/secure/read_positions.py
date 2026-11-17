"""Recheck compatible original-read positions from independent template passes."""

from array import array
from dataclasses import dataclass

import numpy as np

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.models.recovery import ReconstructedSpan
from openaudiocopy.core.models.units import SampleRange

from .agreement import ReadAgreement
from .fragments import DELETED, UNAVAILABLE, UNKNOWN, PairMapping, WordRead
from .frame_sources import select_frames
from .positions import MAX_PACKET_WORDS, offset_positions
from .start_alignment import word_read
from .word_order import order_words


@dataclass(frozen=True, slots=True)
class OrderedReadPositions:
    first_word: int
    word_count: int
    rows: dict[int, array[int]]
    originals: tuple[ReadBlock, ...]


def _offset(
    positions: array[int], words: int, cancel: CancellationToken
) -> tuple[bool, int | None]:
    values = np.frombuffer(positions, dtype=np.intc)
    offset = None
    for first in range(0, len(values), 1024):
        cancel.check()
        chunk = values[first : first + 1024]
        present = (chunk != UNKNOWN) & (chunk != UNAVAILABLE)
        indices = np.flatnonzero(present)
        if not len(indices):
            continue
        coordinates = chunk[present].astype(np.int64)
        if np.any(coordinates < 0) or np.any(coordinates >= words):
            return False, None
        relative = coordinates - (first + indices)
        if offset is None:
            offset = int(relative[0])
        if np.any(relative != offset):
            return False, None

    # An unavailable coordinate is valid only outside the original packet. It
    # cannot hide an in-range position or establish an offset by itself.
    for first in range(0, len(values), 1024):
        cancel.check()
        indices = np.flatnonzero(values[first : first + 1024] == UNAVAILABLE)
        if not len(indices):
            continue
        if offset is None:
            return False, None
        coordinates = first + indices + offset
        if np.any((coordinates >= 0) & (coordinates < words)):
            return False, None
    return True, offset


def _prefix_has_no_slips(
    mapping: PairMapping,
    end_word: int,
    reference_words: int,
    cancel: CancellationToken,
) -> bool:
    """Account for every reported slip without extending the captured prefix."""
    outside_changes = 0
    for boundary in mapping.insertions:
        cancel.check()
        if not end_word <= boundary <= reference_words:
            return False
        # A longer packet's ordinary tail extension is not a sample slip.
        if boundary != reference_words:
            outside_changes += 1

    cursor = 0
    while cursor < len(mapping.positions):
        cancel.check()
        try:
            first = mapping.positions.index(DELETED, cursor)
        except ValueError:
            break
        if first < end_word:
            return False
        cursor = first + 1
        while cursor < len(mapping.positions) and mapping.positions[cursor] == DELETED:
            cursor += 1
        outside_changes += 1

    # An unlocated discontinuity remains a veto. Only explicit later events
    # can explain this count; unknown suffix positions supply no new evidence.
    return outside_changes == mapping.discontinuities


def capture_positions(
    blocks: list[ReadBlock],
    reads: tuple[WordRead, ...],
    maps: list[PairMapping],
    word_count: int,
    origins: list[array[int]],
    first_word: int,
    end_word: int,
    cancel: CancellationToken,
) -> OrderedReadPositions | None:
    """Keep an ordered prefix only when no read slips within that prefix.

    These coordinates may be compared with another independent ordering result.
    They must never become inputs to fragment searches or template selection.
    """
    cancel.check()
    if (
        not 0 <= first_word < word_count <= end_word <= MAX_PACKET_WORDS
        or len(reads) != len(maps)
        or len(reads) != len(origins)
        or not reads
        or any(
            not _prefix_has_no_slips(mapping, end_word, reads[0].words, cancel)
            for mapping in maps
        )
    ):
        return None

    originals = {block.acquisition_id: block for block in blocks}
    if None in originals or len(originals) != len(blocks):
        return None

    rows: dict[int, array[int]] = {}
    for read, origin in zip(reads, origins, strict=True):
        cancel.check()
        block = originals.get(read.acquisition_id)
        if (
            block is None
            or read.acquisition_id in rows
            or not 0 <= read.word_offset <= len(block.pcm) // 2
            or len(origin) != word_count
            or read != word_read(block, read.word_offset)
        ):
            return None

        values = np.frombuffer(origin, dtype=np.intc)
        for first in range(0, len(values), 1024):
            cancel.check()
            if np.any(values[first : first + 1024] >= read.words):
                return None
        positions = offset_positions(origin, read.word_offset, cancel)

        valid, _ = _offset(positions, len(block.pcm) // 2, cancel)
        if not valid:
            return None
        rows[read.acquisition_id] = positions

    return OrderedReadPositions(first_word, word_count, rows, tuple(blocks))


def _merge_positions(
    left: OrderedReadPositions,
    right: OrderedReadPositions,
    blocks: list[ReadBlock],
    cancel: CancellationToken,
) -> OrderedReadPositions | None:
    if left.first_word != right.first_word:
        return None
    if not (
        0 <= left.first_word < left.word_count <= MAX_PACKET_WORDS
        and left.first_word < right.word_count <= MAX_PACKET_WORDS
    ):
        return None
    word_count = max(left.word_count, right.word_count)

    ids = {block.acquisition_id for block in blocks}
    if (
        None in ids
        or len(ids) != len(blocks)
        or (left.rows.keys() | right.rows.keys()) - ids
    ):
        return None

    originals = {block.acquisition_id: block for block in blocks}
    for snapshot in (left, right):
        saved = {block.acquisition_id: block for block in snapshot.originals}
        if len(saved) != len(snapshot.originals) or saved != originals:
            return None

    merged: dict[int, array[int]] = {}
    added = False
    for block in blocks:
        cancel.check()
        assert block.acquisition_id is not None
        before = left.rows.get(block.acquisition_id)
        after = right.rows.get(block.acquisition_id)
        if before is None:
            before = array("i", [UNKNOWN]) * left.word_count
        if after is None:
            after = array("i", [UNKNOWN]) * right.word_count
        if len(before) != left.word_count or len(after) != right.word_count:
            return None

        valid_before, offset_before = _offset(before, len(block.pcm) // 2, cancel)
        valid_after, offset_after = _offset(after, len(block.pcm) // 2, cancel)
        if (
            not valid_before
            or not valid_after
            or offset_before is not None
            and offset_after is not None
            and offset_before != offset_after
        ):
            return None

        positions = array("i", before)
        # A shorter completed prefix supplies no coordinates beyond its end.
        positions.extend(array("i", [UNKNOWN]) * (word_count - left.word_count))
        combined = np.frombuffer(positions, dtype=np.intc)
        incoming = np.frombuffer(after, dtype=np.intc)
        for first in range(0, len(after), 1024):
            cancel.check()
            addition = incoming[first : first + 1024]
            current = combined[first : first + len(addition)]
            if np.any(
                (current != UNKNOWN) & (addition != UNKNOWN) & (current != addition)
            ):
                return None
            filling = (current == UNKNOWN) & (addition != UNKNOWN)
            if np.any(filling):
                np.copyto(current, addition, where=filling)
                added = True
        merged[block.acquisition_id] = positions

    if not added:
        return None
    return OrderedReadPositions(left.first_word, word_count, merged, tuple(blocks))


def reconcile_positions(
    left: OrderedReadPositions,
    right: OrderedReadPositions,
    blocks: list[ReadBlock],
    wanted: SampleRange,
    required: int,
    cancel: CancellationToken,
    *,
    ordering_conflicts: tuple[SampleRange, ...] = (),
) -> tuple[ReadAgreement, tuple[ReconstructedSpan, ...], OrderedReadPositions] | None:
    """Vote once over original acquisitions, never combine rendered audio."""
    cancel.check()
    # One independent pass must already establish the entire required ordering.
    # Combining two unfinished prefixes cannot establish their missing suffix.
    if max(left.word_count, right.word_count) != left.first_word + wanted.frames * 2:
        return None
    positions = _merge_positions(left, right, blocks, cancel)
    if positions is None:
        return None

    # The ordering loop uses the first packet's length as its prefix bound.
    # Every original acquisition, including an entirely unplaced one, still
    # contributes exactly one row to the existing presence and audio votes.
    reads = tuple(
        sorted((word_read(block, 0) for block in blocks), key=lambda read: -read.words)
    )
    if not reads or reads[0].words < positions.word_count:
        return None
    maps = [PairMapping(positions.rows[read.acquisition_id], {}, 0) for read in reads]
    word_count, origins = order_words(
        reads,
        maps,
        positions.word_count,
        required,
        cancel,
        output_conflicts=tuple(
            (positions.first_word + span.start * 2, positions.first_word + span.end * 2)
            for span in ordering_conflicts
        ),
    )
    if word_count != positions.word_count:
        return None

    agreement, sources = select_frames(
        word_count,
        origins,
        reads,
        positions.first_word,
        wanted,
        required,
        cancel,
        ordering_conflicts=ordering_conflicts,
    )
    return agreement, sources, positions
