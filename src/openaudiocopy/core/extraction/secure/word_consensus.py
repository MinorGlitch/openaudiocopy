"""Order original 16-bit words across supported omissions and repetitions."""

from array import array

from openaudiocopy.core.control import CancellationToken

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
) -> bool | None:
    """Decide word presence from established placement, never sample values."""
    electorate = len(votes) + unplaced_reads

    for present in (True, False):
        count = votes.count(present)
        if count >= required and count * 2 > electorate:
            return present

    # Unknown placement remains in the threshold even though it supplies no vote.
    return None


def _insertion(
    boundary: int,
    reads: tuple[WordRead, ...],
    maps: list[PairMapping],
    required: int,
    cancel: CancellationToken,
    unplaced_reads: int,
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

        present = _ordering_vote(votes, required, unplaced_reads)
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
                # Failure to map the tail is unknown evidence. Only an actual
                # established packet end can remove this read from the quorum.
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

        if _ordering_vote(votes, required, unplaced_reads) is not True:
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
) -> tuple[int, list[array[int]]]:
    """Choose topology first. Unknown ordering stops the proven prefix."""
    word_count = 0
    origins = [array("i") for _ in reads]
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
            )
            word_count += added

            for origin, extension in zip(origins, extension_origins, strict=True):
                origin.extend(extension)

            break

        if index in boundaries:
            insertion = _insertion(index, reads, maps, required, cancel, unplaced_reads)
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
        # still independently proved by the whole-frame voter afterwards.
        while (
            boundary_cursor < len(ordered_boundaries)
            and ordered_boundaries[boundary_cursor] <= index
        ):
            boundary_cursor += 1
        stop = min(reads[0].words, index + (end - word_count), (index // 128 + 1) * 128)
        if boundary_cursor < len(ordered_boundaries):
            stop = min(stop, ordered_boundaries[boundary_cursor])
        if len(reads) >= required and len(reads) > unplaced_reads and stop > index:
            segments = [mapping.positions[index:stop] for mapping in maps]
            if all(min(segment) >= 0 for segment in segments):
                for origin, segment in zip(origins, segments, strict=True):
                    origin.extend(segment)
                word_count += stop - index
                index = stop
                continue

        votes: list[bool | None] = []
        positions = [mapping.positions[index] for mapping in maps]

        for position in positions:
            if position == UNAVAILABLE:
                continue

            if position == DELETED:
                votes.append(False)
            elif position >= 0:
                votes.append(True)
            else:
                votes.append(None)

        present = _ordering_vote(votes, required, unplaced_reads)
        if present is None:
            break

        if present:
            word_count += 1

            for origin, position in zip(origins, positions, strict=True):
                origin.append(position)

        index += 1

    return min(word_count, end), origins
