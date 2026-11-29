"""Bounded pairwise mapping of original 16-bit sample words."""

from array import array
from dataclasses import dataclass, replace

import numpy as np
from openaudiocopy_kernels import (
    competing_fragment,
    fragment_occurrences,
    matching_word_prefix,
)

from openaudiocopy.core.control import CancellationToken

from .ordering_evidence import merge_ordering_conflicts
from .positions import MAX_PACKET_WORDS, offset_positions, word_positions

SYNC_WORDS = 32
MAX_SKIP_WORDS = 64
SUBSTITUTION_SEARCH_WORDS = MAX_SKIP_WORDS * 2
MAX_DISCONTINUITIES = 8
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
    # Half-open reference WORD intervals, independent of accepted coordinates.
    ordering_conflicts: tuple[tuple[int, int], ...] = ()


def _common_words(
    left: bytes, right: bytes, a: int, b: int, cancel: CancellationToken
) -> int:
    matched = 0
    while True:
        cancel.check()
        count = matching_word_prefix(left, right, a + matched, b + matched, 512)
        matched += count
        if count < 512:
            return matched


def _fragment_index(
    read: WordRead,
    start: int,
    words: int,
    maximum_skip: int,
    cancel: CancellationToken,
) -> dict[bytes, list[int]]:
    """Index every clean start in one bounded fragment-search window."""
    cancel.check()
    limit = min(maximum_skip, read.words - start - words)
    clear = not any(read.flags[start : start + limit + words])
    indexed: dict[bytes, list[int]] = {}
    for skip in range(limit + 1):
        if not clear and any(read.flags[start + skip : start + skip + words]):
            continue
        key = read.pcm[2 * (start + skip) : 2 * (start + skip + words)]
        indexed.setdefault(key, []).append(skip)
    cancel.check()
    return indexed


def _syncs(
    reference: WordRead,
    observed: WordRead,
    a: int,
    b: int,
    cancel: CancellationToken,
    *,
    words: int = SYNC_WORDS,
    maximum_skip: int = MAX_SKIP_WORDS,
) -> list[tuple[int, int]]:
    """Find clean matching runs after a mismatch, without choosing a tied offset."""
    # Each search examines at most 129 starts per packet. Check cancellation
    # around these bounded scans instead of once for every candidate word.
    indexed = _fragment_index(reference, a, words, maximum_skip, cancel)
    observed_limit = min(maximum_skip, observed.words - b - words)
    observed_clear = not any(observed.flags[b : b + observed_limit + words])
    matches: list[tuple[int, int]] = []

    for skip in range(observed_limit + 1):
        if not observed_clear and any(observed.flags[b + skip : b + skip + words]):
            continue

        key = observed.pcm[2 * (b + skip) : 2 * (b + skip + words)]
        positions = indexed.get(key)
        if positions is not None:
            matches.extend((other, skip) for other in positions if other or skip)

    cancel.check()
    return matches


def _matching_pieces(
    reference: WordRead,
    observed: WordRead,
    a: int,
    b: int,
    cancel: CancellationToken,
) -> list[tuple[int, int]]:
    """Find 32 clean matching words at one unambiguous, unchanged offset.

    Dense substitutions can separate every long matching run. A repeated key
    with the same occurrence positions in both windows establishes no position
    and is omitted. Changed occurrence positions veto the refinement, including
    an extra or missing repetition. Gaps between pieces remain unplaced; this
    fallback cannot infer a replacement, omission or repetition from its flanks.
    """
    cancel.check()
    # Shorter keys may locate exact islands between the longer pieces. Each
    # refinement needs the full coverage and offset checks of its own. A common
    # sample value must not erase unrelated, uniquely placed matching words.
    accepted_starts: set[int] = set()
    words = SYNC_WORDS // 2
    while words:
        cancel.check()
        window = SUBSTITUTION_SEARCH_WORDS + words
        starts = fragment_occurrences(
            reference.pcm[2 * a : 2 * (a + window)],
            reference.flags[a : a + window],
            observed.pcm[2 * b : 2 * (b + window)],
            observed.flags[b : b + window],
            words,
        )
        cancel.check()
        if starts is None:
            break

        # Distinct starts cover at least one additional word apiece. Only
        # small, widely separated sets need the exact union calculation.
        if starts and len(starts) + words - 1 >= SYNC_WORDS:
            accepted_starts.update(starts)
        elif len(starts) * words >= SYNC_WORDS:
            covered = end = 0
            for start in starts:
                stop = start + words
                covered += max(0, stop - max(start, end))
                end = stop
            if covered >= SYNC_WORDS:
                accepted_starts.update(starts)
        words //= 2
    return [(start, start) for start in sorted(accepted_starts)]


def _competing_order(
    reference: WordRead,
    observed: WordRead,
    a: int,
    b: int,
    cancel: CancellationToken,
) -> bool:
    """Recognize positive alternative placement without using it to place PCM.

    Eight words are a diagnostic floor, not an acceptance anchor. Require a
    unique clean fragment at another offset and a clean differing word at the
    current offset. Silence, repeated keys, C2 and lone matching words cannot
    establish this evidence. Inspect ordinary replacement gaps too.
    """
    for words in (SYNC_WORDS // 4, SYNC_WORDS // 2, SYNC_WORDS):
        cancel.check()
        length = SUBSTITUTION_SEARCH_WORDS + words
        conflict = competing_fragment(
            reference.pcm[2 * a : 2 * (a + length)],
            reference.flags[a : a + length],
            observed.pcm[2 * b : 2 * (b + length)],
            observed.flags[b : b + length],
            words,
        )
        cancel.check()
        if conflict is None:
            return False
        if conflict:
            return True
    return False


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
    partial_fragments = False
    ordering_conflicts: tuple[tuple[int, int], ...] = ()
    # Bound search work by packet length, separately from actual sample slips.
    # Shorter pieces may exhaust this budget before the packet ends; the
    # remaining words then stay unknown rather than extending the search.
    search_limit = min(reference.words, observed.words) // SYNC_WORDS + 1

    while a < reference.words and b < observed.words:
        cancel.check()
        length = _common_words(reference.pcm, observed.pcm, a, b, cancel)
        positions[a : a + length] = word_positions(b, b + length)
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

        if searches >= search_limit:
            return PairMapping(
                positions, insertions, discontinuities, True, ordering_conflicts
            )

        searches += 1
        if not ordering_conflicts and _competing_order(
            reference, observed, a, b, cancel
        ):
            # The differing transition precedes the alternative matching run.
            # A later offset may return to its original value, but the match
            # alone does not establish where. Retain the affected suffix.
            ordering_conflicts = merge_ordering_conflicts(
                ordering_conflicts, ((a, reference.words),)
            )
        matches = _syncs(reference, observed, a, b, cancel)
        separate_pieces = False
        if not matches:
            matches = _matching_pieces(reference, observed, a, b, cancel)
            separate_pieces = bool(matches)
            partial_fragments |= separate_pieces
        if not matches:
            return PairMapping(
                positions, insertions, discontinuities, True, ordering_conflicts
            )

        if separate_pieces:
            # One bounded search established these exact islands together. Keep
            # all of them before searching again, rather than spending the
            # packet's search budget repeatedly on one-word advances. Resume at
            # the start of the final contiguous run: splitting that run would
            # lose its clean left flank before a later omission or repetition.
            through = 0
            spans: list[tuple[int, int, int]] = []
            for piece, other in matches:
                if piece < through:
                    continue
                amount = _common_words(
                    reference.pcm, observed.pcm, a + piece, b + other, cancel
                )
                spans.append((piece, other, amount))
                through = piece + amount

            for piece, other, amount in spans[:-1]:
                positions[a + piece : a + piece + amount] = word_positions(
                    b + other, b + other + amount
                )
            last, other, _ = spans[-1]
            a += last
            b += other
            continue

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
                positions,
                insertions,
                discontinuities + int(any(deltas)),
                True,
                ordering_conflicts,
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

        if not clean_left and left == right:
            # A later long anchor can skip an earlier exact piece. Apply the
            # same bounded short-piece checks, retaining only matching words
            # inside that skip. Keep the ordinary anchor and its advance; the
            # nonmatching interior still has no established position.
            mapped_through = 0
            for piece_left, piece_right in _matching_pieces(
                reference, observed, a, b, cancel
            ):
                if piece_left < mapped_through or piece_left >= left:
                    continue
                amount = min(
                    left - piece_left,
                    _common_words(
                        reference.pcm,
                        observed.pcm,
                        a + piece_left,
                        b + piece_right,
                        cancel,
                    ),
                )
                positions[a + piece_left : a + piece_left + amount] = word_positions(
                    b + piece_right, b + piece_right + amount
                )
                mapped_through = piece_left + amount
                partial_fragments = True

        if left != right:
            if discontinuities >= MAX_DISCONTINUITIES:
                return PairMapping(
                    positions, insertions, discontinuities, True, ordering_conflicts
                )
            discontinuities += 1

            if not clean_left or (left and right):
                # Never expose a suffix with a changed coordinate unless the
                # corresponding insertion/deletion has been represented. A
                # replacement of unequal length needs additional matching reads.
                return PairMapping(
                    positions, insertions, discontinuities, True, ordering_conflicts
                )

        if clean_left and right == 0:
            positions[a : a + left] = array("i", [DELETED]) * left
        elif clean_left and left == 0:
            insertions[a] = b, right
        elif clean_left and left == right:
            # Equal-length replacements between unambiguous matching flanks
            # retain their original values as competing observations. Marking
            # them unknown would make reference corruption immune to correction.
            positions[a : a + left] = word_positions(b, b + right)

        # Unequal replacement interiors have no matching word positions.
        a += left
        b += right

    # Reaching the end through separate pieces does not establish positions in
    # their gaps. Force ordering and whole-frame checks instead of allowing the
    # caller to fall back to positional voting over those unknown interiors.
    return PairMapping(
        positions, insertions, discontinuities, partial_fragments, ordering_conflicts
    )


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
    suffix. Reversed packet extensions before the reference start are outside
    its coordinate interval and must not move that start.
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

    positions[reference_start:] = offset_positions(
        suffix.positions, observed_start, cancel
    )
    before = np.frombuffer(prefix.positions, dtype=np.intc)[::-1]
    result = np.frombuffer(positions, dtype=np.intc)
    for first in range(0, reference_start, 1024):
        cancel.check()
        end = min(reference_start, first + 1024)
        source = before[first:end]
        target = result[first:end]
        target[:] = source
        np.subtract(observed_end - 1, source, out=target, where=source >= 0)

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
        merge_ordering_conflicts(
            tuple(
                (reference_start + first, reference_start + end)
                for first, end in suffix.ordering_conflicts
            ),
            tuple(
                (
                    max(0, reference_end - end),
                    min(reference_start, reference_end - first),
                )
                for first, end in prefix.ordering_conflicts
            ),
        ),
    )
