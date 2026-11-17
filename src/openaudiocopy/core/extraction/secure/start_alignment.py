"""Establish a common word coordinate without treating an anchor as a vote."""

from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import chain

from openaudiocopy.core.c2 import word_flags
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.models.units import FRAMES_PER_SECTOR, SampleRange

from .alignment import Anchor
from .fragment_search import find_word_fragment
from .fragments import SYNC_WORDS, WordRead

SEARCH_WORDS = FRAMES_PER_SECTOR * 2
START_WORDS = (SYNC_WORDS, 16, 8)


@dataclass(frozen=True, slots=True)
class StartAlignedReads:
    reads: tuple[WordRead, ...]
    wanted_word: int
    unplaced_reads: int


def word_read(block: ReadBlock, position: int) -> WordRead:
    assert block.acquisition_id is not None

    flags = (
        word_flags(block.c2_masks)
        if block.c2_masks is not None
        else bytes(len(block.pcm) // 2)
    )
    return WordRead(
        block.acquisition_id,
        int(block.start),
        position,
        block.pcm[position * 2 :],
        flags[position:],
    )


def locate_fragment(
    block: ReadBlock,
    key: bytes,
    nominal: int,
    cancel: CancellationToken,
) -> int | None:
    flags = word_flags(block.c2_masks) if block.c2_masks is not None else None
    return find_word_fragment(
        block.pcm,
        key,
        cancel,
        start=nominal - SEARCH_WORDS,
        stop=nominal + SEARCH_WORDS + 1,
        flags=flags,
    )


def locate_word_fragment(
    read: WordRead,
    key: bytes,
    nominal: int,
    cancel: CancellationToken,
) -> int | None:
    """Keep original word-level C2 flags when locating a cropped observation."""
    return find_word_fragment(
        read.pcm,
        key,
        cancel,
        start=nominal - SEARCH_WORDS,
        stop=nominal + SEARCH_WORDS + 1,
        flags=read.flags,
    )


def _prefer_supported_reference(
    reads: list[WordRead],
    end_word: int,
    total_reads: int,
    required: int,
    cancel: CancellationToken,
) -> bool:
    """Prefer an observed template shared by a strict majority of acquisitions.

    Sparse value damage can exceed the pair mapper's local search window. An
    arbitrarily chosen damaged template must not hide the intact majority behind
    unknown mappings. This only chooses the template; mapping and whole-frame
    acceptance still account for every read, including unplaced observations.
    """
    prefixes: dict[int, bytes] = {}

    for read in reads:
        cancel.check()

        if read.words >= end_word and not any(read.flags[:end_word]):
            prefixes[read.acquisition_id] = read.pcm[: end_word * 2]

    counts = Counter(prefixes.values())
    if not counts:
        return False

    prefix, count = counts.most_common(1)[0]
    if count < required or count * 2 <= total_reads:
        return False

    # Reads already prefer longer context. Keep that preference among members
    # of the agreeing group rather than shortening the reconstruction template.
    for index, read in enumerate(reads):
        if prefixes.get(read.acquisition_id) == prefix:
            reads.insert(0, reads.pop(index))
            return True

    return False


def _prefer_anchor_reference(
    reads: list[WordRead],
    anchor: Anchor,
    wanted: SampleRange,
    wanted_word: int,
    cancel: CancellationToken,
) -> None:
    """Prefer an actual clean original when known overlap starts inside the read.

    A later anchor key can locate a packet while discarding its requested prefix.
    Prefix keys keep that prefix, but may place a longer damaged original first.
    Matching known overlap only ranks an already placed original; the anchor is
    never another observation and every frame still needs its ordinary votes.
    """
    first = (wanted.start - anchor.start) * 2
    if wanted_word < 0 or not 0 <= first < len(anchor.pcm) // 2:
        return
    key = anchor.pcm[first * 2 :]
    if len(key) < SYNC_WORDS * 2:
        return

    for index, read in enumerate(reads):
        cancel.check()
        end = wanted_word + len(key) // 2
        if read.pcm[wanted_word * 2 : end * 2] == key and not any(
            read.flags[wanted_word:end]
        ):
            reads.insert(0, reads.pop(index))
            return


def _constant_prefix_keys(
    blocks: list[ReadBlock],
    wanted: SampleRange,
    required: int,
    cancel: CancellationToken,
    nominal_reads_from: int = 0,
    unplaced_starts: frozenset[int] = frozenset(),
) -> Iterator[tuple[int, bytes, bytes]]:
    """Use the first distinct audio after a constant prefix to establish position.

    The prefix must contain one repeated 16-bit value, so shifting its word or
    stereo phase cannot change its audio. The following fragment still needs a
    strict majority at its nominal position and unique placement in each read.
    A subdivided silent range can use its retained following context, bounded
    to SEARCH_WORDS beyond the requested end, including the complete fragment.
    """
    counts: Counter[tuple[int, bytes, bytes]] = Counter()
    for block in blocks[nominal_reads_from:]:
        cancel.check()
        if block.acquisition_id in unplaced_starts:
            continue
        offset = (wanted.start - block.start * FRAMES_PER_SECTOR) * 4
        if offset < 0 or offset >= len(block.pcm):
            continue
        pcm = block.pcm[offset:]
        limit = min(
            wanted.frames * 2 + SEARCH_WORDS - SYNC_WORDS,
            len(pcm) // 2 - SYNC_WORDS,
        )
        if limit < 1:
            continue

        word = pcm[:2]
        low, high = 1, limit
        while low < high:
            cancel.check()
            middle = (low + high + 1) // 2
            if pcm[: middle * 2] == word * middle:
                low = middle
            else:
                high = middle - 1
        if pcm[low * 2 : (low + 1) * 2] == word:
            continue

        end = (low + SYNC_WORDS) * 2
        if block.c2_masks is not None and any(
            block.c2_masks[offset // 4 : (offset + end + 3) // 4]
        ):
            continue
        key = pcm[low * 2 : end]
        counts[(int(wanted.start) * 2 + low, key, word * low)] += 1

    for fragment, count in counts.most_common():
        if count >= required and count * 2 > len(blocks):
            yield fragment


def _preserves_start_positions(
    previous: StartAlignedReads, candidate: StartAlignedReads
) -> bool:
    """Keep every established position without changing the reconstruction span."""
    # Earlier context may itself contain damage. Adding it can block previously
    # recoverable audio even when the projected target coordinates agree.
    if candidate.wanted_word != previous.wanted_word:
        return False

    positions = {
        read.acquisition_id: read.word_offset + candidate.wanted_word
        for read in candidate.reads
    }
    return all(
        positions.get(read.acquisition_id) == read.word_offset + previous.wanted_word
        for read in previous.reads
    )


def anchor_keys(anchor: Anchor, wanted: SampleRange) -> list[tuple[int, bytes]]:
    """Known overlap fragments used for per-original word placement."""
    keys: list[tuple[int, bytes]] = []
    # A key after the requested beginning cannot establish its missing
    # prefix. Try the same existing start-key lengths at this known
    # coordinate before falling back to later overlap fragments.
    first = (wanted.start - anchor.start) * 2
    if 0 <= first < len(anchor.pcm) // 2:
        for words in START_WORDS:
            key = anchor.pcm[first * 2 : (first + words) * 2]
            if len(key) == words * 2:
                keys.append((int(wanted.start) * 2, key))
    last = len(anchor.pcm) // 2 - SYNC_WORDS
    offsets = list(range(last, -1, -SYNC_WORDS))
    if anchor.start > wanted.start:
        # This anchor establishes only a suffix of the request. Start at
        # its earliest known word; selecting its tail would discard valid
        # suffix coordinates while still leaving the prefix unknown. Keep
        # every prior key window: a remainder offset may be the only clean
        # fragment when C2 excludes its neighbors.
        offsets.reverse()
        if offsets and offsets[0] != 0:
            offsets.insert(0, 0)
    for offset in offsets:
        keys.append(
            (
                int(anchor.start) * 2 + offset,
                anchor.pcm[2 * offset : 2 * (offset + SYNC_WORDS)],
            )
        )
    return keys


def align_starts(
    blocks: list[ReadBlock],
    wanted: SampleRange,
    anchor: Anchor | None,
    required: int,
    cancel: CancellationToken,
    *,
    nominal_reads_from: int = 0,
    unplaced_starts: frozenset[int] = frozenset(),
) -> StartAlignedReads | None:
    """Require a unique clean starting fragment in each admitted original acquisition.

    Previous accepted audio supplies coordinates only. Without it, a strict
    majority must agree at the nominal start of the requested block. Repetitive
    fragments with multiple placements do not establish channel phase.
    """
    keys: list[tuple[int, bytes]] = []

    if anchor is not None:
        keys = anchor_keys(anchor, wanted)
    else:
        # A damaged word after a short, unique common prefix should not erase
        # the known start coordinate. Shorter starting fragments still need a strict
        # majority and a unique placement in each admitted acquisition.
        for words in START_WORDS:
            counts: Counter[bytes] = Counter()

            # Reads inherited from a parent may have slipped before this new
            # child boundary. They can match a known coordinate, but cannot
            # establish it by agreeing on the same misplaced suffix.
            for block in blocks[nominal_reads_from:]:
                if block.acquisition_id in unplaced_starts:
                    continue
                offset = (wanted.start - block.start * FRAMES_PER_SECTOR) * 4
                key = block.pcm[offset : offset + words * 2]

                if len(key) == words * 2 and (
                    block.c2_masks is None
                    or not any(block.c2_masks[offset // 4 : (offset + len(key)) // 4])
                ):
                    counts[key] += 1

            if counts:
                key, votes = counts.most_common(1)[0]

                if nominal_reads_from or unplaced_starts:
                    total = len(blocks)
                else:
                    total = counts.total()
                if votes >= required and votes * 2 > total:
                    keys.append((int(wanted.start) * 2, key))

    constant_keys = (
        _constant_prefix_keys(
            blocks, wanted, required, cancel, nominal_reads_from, unplaced_starts
        )
        if anchor is None
        else ()
    )
    best: StartAlignedReads | None = None
    for coordinate, key, prefix in chain(
        ((coordinate, key, b"") for coordinate, key in keys), constant_keys
    ):
        reads: list[WordRead] = []

        for block in blocks:
            cancel.check()
            nominal = coordinate - block.start * FRAMES_PER_SECTOR * 2
            position = locate_fragment(block, key, nominal, cancel)
            if position is None:
                continue

            if prefix:
                first = position * 2 - len(prefix)
                if first < 0 or block.pcm[first : position * 2] != prefix:
                    continue
                if block.c2_masks is not None and any(
                    block.c2_masks[first // 4 : (position + 1) // 2]
                ):
                    continue
                position -= len(prefix) // 2
            reads.append(word_read(block, position))

        if len(reads) >= required and len(reads) * 2 > len(blocks):
            wanted_word = int(wanted.start) * 2 - coordinate + len(prefix) // 2
            candidate = StartAlignedReads(
                tuple(reads),
                wanted_word,
                len(blocks) - len(reads),
            )
            if best is None or (
                len(candidate.reads) > len(best.reads)
                and _preserves_start_positions(best, candidate)
            ):
                best = candidate
            if best.unplaced_reads == 0:
                break

    if best is None:
        return None

    # A longer key can include a damaged word and exclude useful observations.
    # Prefer a uniquely placed key admitting more originals only when it retains
    # every position already established. Search lengths and thresholds stay fixed.
    reads = list(best.reads)
    reads.sort(key=lambda read: (-read.words, read.acquisition_id))
    supported = _prefer_supported_reference(
        reads,
        best.wanted_word + wanted.frames * 2,
        len(blocks),
        required,
        cancel,
    )
    if not supported and anchor is not None:
        _prefer_anchor_reference(reads, anchor, wanted, best.wanted_word, cancel)
    return StartAlignedReads(tuple(reads), best.wanted_word, best.unplaced_reads)
