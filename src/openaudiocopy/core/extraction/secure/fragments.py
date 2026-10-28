"""Bounded pairwise mapping of original 16-bit sample words."""

from array import array
from dataclasses import dataclass, replace

from openaudiocopy.core.control import CancellationToken

SYNC_WORDS = 32
MAX_SKIP_WORDS = 64
MAX_DISCONTINUITIES = 8
MAX_PACKET_WORDS = 96_000
UNKNOWN = -2
DELETED = -1
UNAVAILABLE = -3


@dataclass(frozen=True, slots=True)
class WordRead:
    acquisition_id: int
    read_start: int
    word_offset: int
    pcm: bytes
    flags: bytes

    @property
    def words(self) -> int:
        return len(self.pcm) // 2


@dataclass(frozen=True, slots=True)
class PairMapping:
    positions: array[int]
    insertions: dict[int, tuple[int, int]]
    discontinuities: int
    ambiguous: bool = False


def _common_words(
    left: bytes, right: bytes, a: int, b: int, cancel: CancellationToken
) -> int:
    first = a
    limit = min(len(left) // 2 - a, len(right) // 2 - b)

    while a - first + SYNC_WORDS <= limit:
        cancel.check()

        if left[2 * a : 2 * (a + SYNC_WORDS)] != right[2 * b : 2 * (b + SYNC_WORDS)]:
            break

        a += SYNC_WORDS
        b += SYNC_WORDS

    while a - first < limit and left[2 * a : 2 * a + 2] == right[2 * b : 2 * b + 2]:
        a += 1
        b += 1

    return a - first


def _syncs(
    reference: WordRead,
    observed: WordRead,
    a: int,
    b: int,
    cancel: CancellationToken,
) -> list[tuple[int, int]]:
    """Find clean matching runs after a mismatch, without choosing a tied offset."""
    indexed: dict[bytes, list[int]] = {}

    for skip in range(min(MAX_SKIP_WORDS, reference.words - a - SYNC_WORDS) + 1):
        cancel.check()

        if not any(reference.flags[a + skip : a + skip + SYNC_WORDS]):
            key = reference.pcm[2 * (a + skip) : 2 * (a + skip + SYNC_WORDS)]
            indexed.setdefault(key, []).append(skip)

    matches: list[tuple[int, int]] = []

    for skip in range(min(MAX_SKIP_WORDS, observed.words - b - SYNC_WORDS) + 1):
        cancel.check()

        if any(observed.flags[b + skip : b + skip + SYNC_WORDS]):
            continue

        key = observed.pcm[2 * (b + skip) : 2 * (b + skip + SYNC_WORDS)]
        matches.extend((other, skip) for other in indexed.get(key, ()) if other or skip)

    return matches


def map_read(
    reference: WordRead, observed: WordRead, cancel: CancellationToken
) -> PairMapping:
    """Keep exact fragments; infer skips only between clean matching anchors.

    Positions map reference words to original observation words. DELETED is a
    supported absence; UNKNOWN supplies no vote. Insertions are original word
    spans, not manufactured audio. Conflicting synchronization offsets retain
    the preceding fragments but leave the remaining placement unknown.
    """
    if max(reference.words, observed.words) > MAX_PACKET_WORDS:
        raise ValueError("Fragment mapping exceeds its packet bound")

    positions = array("i", [UNKNOWN]) * reference.words
    insertions: dict[int, tuple[int, int]] = {}
    a = b = discontinuities = searches = 0

    while a < reference.words and b < observed.words:
        cancel.check()
        length = _common_words(reference.pcm, observed.pcm, a, b, cancel)
        positions[a : a + length] = array("i", range(b, b + length))
        a += length
        b += length

        if a == reference.words or b == observed.words:
            # A longer observation may supply a supported extension of a
            # reference truncated by a duplication near its packet end.
            if a == reference.words and b < observed.words and length >= SYNC_WORDS:
                insertions[a] = b, observed.words - b
            elif b == observed.words and a < reference.words and length >= SYNC_WORDS:
                positions[a:] = array("i", [UNAVAILABLE]) * (reference.words - a)

            break

        if searches >= MAX_DISCONTINUITIES:
            return PairMapping(positions, insertions, discontinuities, True)

        searches += 1
        matches = _syncs(reference, observed, a, b, cancel)
        if not matches:
            return PairMapping(positions, insertions, discontinuities, True)

        left, right = min(matches, key=lambda pair: sum(pair))
        # A later, disjoint matching fragment can follow another real slip.
        # Only competing placements of this first anchor make it ambiguous.
        deltas = {
            other_right - other_left
            for other_left, other_right in matches
            if abs(other_left - left) < SYNC_WORDS
            or abs(other_right - right) < SYNC_WORDS
        }
        if not matches or len(deltas) != 1:
            return PairMapping(
                positions, insertions, discontinuities + int(any(deltas)), True
            )

        clean_left = False

        # A nearby C2 flag need not erase an earlier clean matching fragment.
        for back in range(min(length - SYNC_WORDS, MAX_SKIP_WORDS) + 1):
            cancel.check()

            if not any(reference.flags[a - back - SYNC_WORDS : a - back]) and not any(
                observed.flags[b - back - SYNC_WORDS : b - back]
            ):
                clean_left = True
                break

        if left != right:
            discontinuities += 1

            if not clean_left or (left and right):
                # Never expose a suffix with a changed coordinate unless the
                # corresponding insertion/deletion has been represented. A
                # replacement of unequal length needs evidence we do not have.
                return PairMapping(positions, insertions, discontinuities, True)

        if clean_left and right == 0:
            positions[a : a + left] = array("i", [DELETED]) * left
        elif clean_left and left == 0:
            insertions[a] = b, right
        elif clean_left and left == right:
            # Equal-length replacements between unambiguous matching flanks
            # retain their original values as competing observations. Marking
            # them unknown would make reference corruption immune to correction.
            positions[a : a + left] = array("i", range(b, b + right))

        # Unequal replacement interiors have no proven word correspondence.
        a += left
        b += right

    return PairMapping(positions, insertions, discontinuities)


def _reversed_prefix(read: WordRead, end: int) -> WordRead:
    words = array("H")
    words.frombytes(read.pcm[: end * 2])
    words.reverse()

    return replace(read, pcm=words.tobytes(), flags=read.flags[:end][::-1])


def map_from_fragment(
    reference: WordRead,
    observed: WordRead,
    reference_start: int,
    observed_start: int,
    cancel: CancellationToken,
) -> PairMapping:
    """Extend a separately established clean fragment in both directions.

    Indices always name original observation words. A failed backward mapping
    leaves the prefix unknown without throwing away the independently placed
    suffix. Reversed packet extensions before the reference root are outside
    its coordinate interval and must not move that root.
    """
    suffix = map_read(
        replace(
            reference,
            pcm=reference.pcm[reference_start * 2 :],
            flags=reference.flags[reference_start:],
        ),
        replace(
            observed,
            pcm=observed.pcm[observed_start * 2 :],
            flags=observed.flags[observed_start:],
        ),
        cancel,
    )
    reference_end, observed_end = (
        reference_start + SYNC_WORDS,
        observed_start + SYNC_WORDS,
    )
    prefix = map_read(
        _reversed_prefix(reference, reference_end),
        _reversed_prefix(observed, observed_end),
        cancel,
    )
    positions = array("i", [UNKNOWN]) * reference.words

    for index, position in enumerate(suffix.positions, reference_start):
        if index % 1024 == 0:
            cancel.check()

        positions[index] = observed_start + position if position >= 0 else position

    for index in range(reference_start):
        if index % 1024 == 0:
            cancel.check()

        position = prefix.positions[reference_end - index - 1]
        positions[index] = observed_end - position - 1 if position >= 0 else position

    insertions = {
        reference_start + boundary: (observed_start + start, length)
        for boundary, (start, length) in suffix.insertions.items()
    }

    for boundary, (start, length) in prefix.insertions.items():
        forward_boundary = reference_end - boundary

        if 0 < forward_boundary <= reference_start:
            insertions[forward_boundary] = observed_end - start - length, length

    return PairMapping(
        positions,
        insertions,
        prefix.discontinuities + suffix.discontinuities,
        prefix.ambiguous or suffix.ambiguous,
    )
