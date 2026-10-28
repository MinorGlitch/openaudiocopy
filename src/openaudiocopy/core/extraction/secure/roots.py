"""Establish a common word coordinate without treating an anchor as a vote."""

from collections import Counter
from dataclasses import dataclass

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.models.units import FRAMES_PER_SECTOR, SampleRange

from .alignment import Anchor
from .fragments import SYNC_WORDS, WordRead

SEARCH_WORDS = FRAMES_PER_SECTOR * 2


@dataclass(frozen=True, slots=True)
class RootedReads:
    reads: tuple[WordRead, ...]
    wanted_word: int
    unplaced_reads: int


def word_read(block: ReadBlock, position: int) -> WordRead:
    assert block.acquisition_id is not None

    flags = bytearray(len(block.pcm) // 2)
    if block.c2_errors is not None:
        flags[::2] = block.c2_errors
        flags[1::2] = block.c2_errors
    return WordRead(
        block.acquisition_id,
        int(block.start),
        position,
        block.pcm[position * 2 :],
        bytes(flags[position:]),
    )


def locate_fragment(
    block: ReadBlock,
    key: bytes,
    nominal: int,
    cancel: CancellationToken,
) -> int | None:
    low = max(0, nominal - SEARCH_WORDS)
    high = min(len(block.pcm) // 2 - len(key) // 2, nominal + SEARCH_WORDS)
    found: int | None = None
    cursor = low * 2

    while cursor <= high * 2:
        cancel.check()
        match = block.pcm.find(key, cursor, high * 2 + len(key))
        if match < 0:
            break

        cursor = match + 1

        if match % 2:
            continue

        first = match // 4
        last = (match + len(key) + 3) // 4
        if block.c2_errors is not None and any(block.c2_errors[first:last]):
            continue

        if found is not None:
            return None

        found = match // 2

    return found


def root_reads(
    blocks: list[ReadBlock],
    wanted: SampleRange,
    anchor: Anchor | None,
    required: int,
    cancel: CancellationToken,
) -> RootedReads | None:
    """Require a unique clean root in each admitted original acquisition.

    Previous accepted audio supplies coordinates only. Without it, a strict
    majority must agree at the nominal start of the requested block. Repetitive
    roots with multiple placements do not establish channel phase.
    """
    keys: list[tuple[int, bytes]] = []

    if anchor is not None:
        for offset in range(len(anchor.pcm) // 2 - SYNC_WORDS, -1, -SYNC_WORDS):
            keys.append(
                (
                    int(anchor.start) * 2 + offset,
                    anchor.pcm[2 * offset : 2 * (offset + SYNC_WORDS)],
                )
            )
    else:
        # A damaged word after a short, unique common prefix should not erase
        # the known start coordinate. Every shorter root still needs a strict
        # majority and a unique placement in each admitted acquisition.
        for words in (SYNC_WORDS, 16, 8):
            counts: Counter[bytes] = Counter()

            for block in blocks:
                offset = (wanted.start - block.start * FRAMES_PER_SECTOR) * 4
                key = block.pcm[offset : offset + words * 2]

                if len(key) == words * 2 and (
                    block.c2_errors is None
                    or not any(block.c2_errors[offset // 4 : (offset + len(key)) // 4])
                ):
                    counts[key] += 1

            if counts:
                key, votes = counts.most_common(1)[0]

                if votes >= required and votes * 2 > counts.total():
                    keys.append((int(wanted.start) * 2, key))

    for coordinate, key in keys:
        reads: list[WordRead] = []

        for block in blocks:
            cancel.check()
            nominal = coordinate - block.start * FRAMES_PER_SECTOR * 2
            position = locate_fragment(block, key, nominal, cancel)
            if position is None:
                continue

            reads.append(word_read(block, position))

        if len(reads) >= required and len(reads) * 2 > len(blocks):
            # Longest available context is a template, not an extra observation.
            reads.sort(key=lambda read: (-read.words, read.acquisition_id))
            return RootedReads(
                tuple(reads),
                int(wanted.start) * 2 - coordinate,
                len(blocks) - len(reads),
            )

    return None
