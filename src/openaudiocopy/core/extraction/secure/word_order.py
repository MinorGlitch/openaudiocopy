"""Order original 16-bit words across supported omissions and repetitions."""

from array import array

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.recovery import RECOVERY_CLEAN_READS

from .confidence import required_support
from .fragments import (
    DELETED,
    MAX_SKIP_WORDS,
    UNAVAILABLE,
    UNKNOWN,
    PairMapping,
    WordRead,
)


def _ordering_vote(
    votes: list[bool | None],
    required: int,
    unplaced_reads: int,
    *,
    ordering_conflict: bool = False,
    clean_required: int = RECOVERY_CLEAN_READS,
) -> bool | None:
    """Decide word presence from established placement, never sample values."""
    electorate = len(votes) + unplaced_reads

    for present in (True, False):
        count = votes.count(present)
        if count >= required_support(
            count,
            electorate,
            required,
            ordering_conflict=ordering_conflict,
            clean_required=clean_required,
        ):
            return present

    # Unknown placement remains in the threshold even though it supplies no vote.
    return None


def _isolated_word_present(
    read: WordRead,
    mapping: PairMapping,
    index: int,
    boundaries: set[int],
) -> bool:
    """Count one slot between frozen neighbors without choosing its value."""
    if (
        not 0 < index < len(mapping.positions) - 1
        or index in boundaries
        or index + 1 in boundaries
    ):
        return False

    before = mapping.positions[index - 1]
    after = mapping.positions[index + 1]
    return before >= 0 and after == before + 2 and after < read.words


def _insertion(
    boundary: int,
    reads: tuple[WordRead, ...],
    maps: list[PairMapping],
    required: int,
    cancel: CancellationToken,
    unplaced_reads: int,
    ordering_conflict: bool,
    output_mask: bytearray,
    output_word: int,
    clean_required: int,
) -> tuple[int, list[array[int]]] | None:
    placements: list[tuple[int, int] | None] = []

    for read, mapping in zip(reads, maps, strict=True):
        inserted = mapping.insertions.get(boundary)

        if inserted is not None:
            placements.append(inserted)
        elif 0 < boundary < len(mapping.positions):
            left, right = boundary - 1, boundary

            while left >= 0 and mapping.positions[left] == DELETED:
                left -= 1

            while (
                right < len(mapping.positions) and mapping.positions[right] == DELETED
            ):
                right += 1

            before = mapping.positions[left] if left >= 0 else UNKNOWN
            after = (
                mapping.positions[right] if right < len(mapping.positions) else UNKNOWN
            )
            placements.append(
                (0, 0)
                if before >= 0
                and after == before + 1
                and not any(read.flags[before : after + 1])
                else None
            )
        else:
            placements.append(None)

    origins = [array("i") for _ in reads]

    # Vote for the insertion's extent. C2 flags on its contents do not invalidate
    # a length already established by the mapper's matching flanks.
    for index in range(MAX_SKIP_WORDS + 1):
        cancel.check()
        votes: list[bool | None] = []
        positions: list[int] = []

        for placement in placements:
            if placement is None:
                votes.append(None)
                positions.append(UNKNOWN)
            elif index >= placement[1]:
                votes.append(False)
                positions.append(DELETED)
            else:
                position = placement[0] + index
                votes.append(True)
                positions.append(position)

        present = _ordering_vote(
            votes,
            required,
            unplaced_reads,
            ordering_conflict=ordering_conflict
            or bool(output_mask[output_word + index]),
            clean_required=clean_required,
        )
        if present is None:
            return None

        if not present:
            return index, origins

        for origin, position in zip(origins, positions, strict=True):
            origin.append(position)

    return None


def _extension(
    reads: tuple[WordRead, ...],
    maps: list[PairMapping],
    words: int,
    required: int,
    cancel: CancellationToken,
    unplaced_reads: int,
    ordering_conflict: bool,
    output_mask: bytearray,
    output_word: int,
    clean_required: int,
) -> tuple[int, list[array[int]]]:
    """A packet ending supplies no vote against a longer packet's audio."""
    word_count = 0
    origins = [array("i") for _ in reads]

    for index in range(words):
        cancel.check()
        votes: list[bool | None] = []
        positions: list[int] = []

        for read, mapping in zip(reads, maps, strict=True):
            extension = mapping.insertions.get(reads[0].words)
            if extension is None:
                # Unknown tail placement still counts against the majority. Only a
                # known packet end can remove this read from the vote count.
                last = mapping.positions[-1]

                if last == UNAVAILABLE or last >= 0 and last + 1 == read.words:
                    positions.append(UNAVAILABLE)
                else:
                    positions.append(UNKNOWN)
                    votes.append(None)

                continue

            if index >= extension[1]:
                positions.append(UNAVAILABLE)
                continue

            position = extension[0] + index
            positions.append(position)
            votes.append(True)

        if (
            _ordering_vote(
                votes,
                required,
                unplaced_reads,
                ordering_conflict=ordering_conflict
                or bool(output_mask[output_word + index]),
                clean_required=clean_required,
            )
            is not True
        ):
            break

        word_count += 1

        for origin, position in zip(origins, positions, strict=True):
            origin.append(position)

    return word_count, origins


def order_words(
    reads: tuple[WordRead, ...],
    maps: list[PairMapping],
    end: int,
    required: int,
    cancel: CancellationToken,
    *,
    unplaced_reads: int = 0,
    ordering_conflicts: tuple[tuple[int, int], ...] = (),
    output_conflicts: tuple[tuple[int, int], ...] = (),
    clean_required: int = RECOVERY_CLEAN_READS,
) -> tuple[int, list[array[int]]]:
    """Choose sample ordering first; stop at the first unresolved position."""
    word_count = 0
    origins = [array("i") for _ in reads]
    if end <= 0:
        # A later anchor can place the entire request before these mapped words.
        cancel.check()
        return word_count, origins

    conflicts = (
        *ordering_conflicts,
        *(span for mapping in maps for span in mapping.ordering_conflicts),
    )
    order_mask = bytearray(reads[0].words + 1)
    output_mask = bytearray(end + MAX_SKIP_WORDS + 1)
    for first, last in output_conflicts:
        first, last = max(0, first), min(len(output_mask), last)
        if first < last:
            output_mask[first:last] = b"\x01" * (last - first)
    for first, last in conflicts:
        first, last = max(0, first), min(len(order_mask), last)
        if first < last:
            order_mask[first:last] = b"\x01" * (last - first)
    boundaries = {
        boundary
        for mapping in maps
        for boundary in mapping.insertions
        if boundary < reads[0].words
    }

    ordered_boundaries = sorted(boundaries)
    boundary_cursor = 0
    index = 0
    while index <= reads[0].words:
        if index % 128 == 0:
            cancel.check()

        if word_count >= end:
            break

        if index == reads[0].words:
            added, extension_origins = _extension(
                reads,
                maps,
                end - word_count,
                required,
                cancel,
                unplaced_reads,
                bool(order_mask[index]),
                output_mask,
                word_count,
                clean_required,
            )
            word_count += added

            for origin, extension in zip(origins, extension_origins, strict=True):
                origin.extend(extension)

            break

        if index in boundaries:
            insertion = _insertion(
                index,
                reads,
                maps,
                required,
                cancel,
                unplaced_reads,
                bool(order_mask[index]),
                output_mask,
                word_count,
                clean_required,
            )
            if insertion is None:
                break

            added, positions = insertion
            word_count += added

            for origin, positions_for_read in zip(origins, positions, strict=True):
                origin.extend(positions_for_read)

            if word_count >= end:
                break

        # A span placed in every read has unanimous presence votes at every
        # word. Copy its original coordinates in bulk; audio values and C2 are
        # still checked independently by the whole-frame voter afterwards.
        # Try once per span. Retrying a failed bulk check at every following
        # word repeatedly scans the same damaged positions.
        while (
            boundary_cursor < len(ordered_boundaries)
            and ordered_boundaries[boundary_cursor] <= index
        ):
            boundary_cursor += 1
        stop = min(reads[0].words, index + (end - word_count), (index // 128 + 1) * 128)
        if boundary_cursor < len(ordered_boundaries):
            stop = min(stop, ordered_boundaries[boundary_cursor])
        if (
            index % 128 == 0
            and len(reads)
            >= required_support(
                len(reads),
                len(reads) + unplaced_reads,
                required,
                clean_required=clean_required,
            )
            and not any(order_mask[index:stop])
            and not any(output_mask[word_count : word_count + stop - index])
            and stop > index
        ):
            segments = [mapping.positions[index:stop] for mapping in maps]
            if all(min(segment) >= 0 for segment in segments):
                for origin, segment in zip(origins, segments, strict=True):
                    origin.extend(segment)
                word_count += stop - index
                index = stop
                continue

        votes: list[bool | None] = []
        positions = [mapping.positions[index] for mapping in maps]

        for read, mapping, position in zip(reads, maps, positions, strict=True):
            if position == UNAVAILABLE:
                continue

            if position == DELETED:
                votes.append(False)
            elif position >= 0:
                votes.append(True)
            elif position == UNKNOWN and _isolated_word_present(
                read, mapping, index, boundaries
            ):
                # Exactly one original word fits between these known neighbors.
                # Keep its coordinate UNKNOWN here: only the later whole-frame
                # check may locate it, after the output slots are ordered. These
                # presence votes never fill maps or supply search anchors.
                votes.append(True)
            else:
                votes.append(None)

        present = _ordering_vote(
            votes,
            required,
            unplaced_reads,
            ordering_conflict=bool(order_mask[index] or output_mask[word_count]),
            clean_required=clean_required,
        )
        if present is None:
            break

        if present:
            word_count += 1

            for origin, position in zip(origins, positions, strict=True):
                origin.append(position)

        index += 1

    return min(word_count, end), origins
