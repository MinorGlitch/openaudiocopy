"""Check original-to-original agreement independently of the retained overlap."""

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.models.units import (
    FRAMES_PER_SECTOR,
    SampleFramePosition,
    SampleRange,
)

from .alignment import Anchor
from .fragment_search import find_word_fragment
from .fragments import WordRead
from .start_alignment import SEARCH_WORDS, anchor_keys, locate_word_fragment, word_read


def _outside_anchor(
    observed: WordRead,
    first: int,
    key: bytes,
    anchor: Anchor,
    donors: list[tuple[WordRead, int]],
    required: int,
    total: int,
    cancel: CancellationToken,
) -> bool:
    """Locate a whole clean passage outside the anchor using frozen originals.

    This only distinguishes missing overlap from competing overlap. It supplies
    neither a vote nor a mapping to reconstruction. Every raw occurrence of the
    anchor must agree with the same translation; repeats cannot hide behind C2.
    """
    if len(donors) < required or len(donors) * 2 <= total:
        return False
    observed_anchor = find_word_fragment(observed.pcm, anchor.pcm, cancel)
    if anchor.pcm in observed.pcm and (
        observed_anchor is None
        or any(observed.flags[observed_anchor : observed_anchor + len(anchor.pcm) // 2])
    ):
        return False
    proof = anchor.pcm if observed_anchor is not None else key
    proof_first = observed_anchor if observed_anchor is not None else first
    if find_word_fragment(observed.pcm, proof, cancel) != proof_first:
        return False

    source = SampleRange(
        anchor.start, SampleFramePosition(anchor.start + len(proof) // 4)
    )
    fragments = anchor_keys(Anchor(anchor.start, proof), source)
    unique = [
        (coordinate - anchor.start * 2, fragment)
        for coordinate, fragment in fragments
        if find_word_fragment(observed.pcm, fragment, cancel)
        == proof_first + coordinate - anchor.start * 2
    ]
    if not unique:
        return False

    position: int | None = None
    supporters = 0
    passage_located = False
    anchor_start = anchor.start * 2
    anchor_end = anchor_start + len(anchor.pcm) // 2
    for donor, anchor_word in donors:
        cancel.check()
        match = find_word_fragment(donor.pcm, proof, cancel)
        if match is None:
            continue
        if not any(
            find_word_fragment(donor.pcm, fragment, cancel) == match + offset
            for offset, fragment in unique
        ):
            continue
        offset = match - proof_first
        start = anchor_start - anchor_word + offset
        passage_start = start + first
        if passage_start < anchor_end and passage_start + len(key) // 2 > anchor_start:
            return False
        if observed_anchor is not None and start + observed_anchor != anchor_start:
            return False
        if position is not None and start != position:
            return False
        position = start

        low = max(0, -offset)
        high = min(observed.words, donor.words - offset)
        if (
            high - low < len(key) // 2
            or any(observed.flags[low:high])
            or any(donor.flags[low + offset : high + offset])
            or observed.pcm[low * 2 : high * 2]
            != donor.pcm[(low + offset) * 2 : (high + offset) * 2]
        ):
            continue
        supporters += 1
        # A shared anchor can locate the packet's overlap, but cannot explain
        # an otherwise unseen prefix. The nominal rival passage itself must
        # occur at the same translated position in a supporting original.
        if find_word_fragment(donor.pcm, key, cancel) == first + offset:
            passage_located = True

    return passage_located and supporters >= required and supporters * 2 > total


def competing_anchor_reads(
    blocks: list[ReadBlock],
    anchor: Anchor,
    required: int,
    cancel: CancellationToken,
) -> tuple[int, ...]:
    """Find a corroborated clean overlap that the anchor cannot place.

    Requested addresses bound the search, but never establish output positions.
    A rival invalidates exclusive reliance on this anchor; it does not identify
    which group is correct. Missing, flagged or repetitive overlap alone is not
    counterevidence. Use the existing word locator so ordinary odd-word jitter
    does not turn into an apparent rival.
    """
    cancel.check()
    if len(blocks) < required or not anchor.pcm:
        return ()

    source = SampleRange(
        anchor.start,
        SampleFramePosition(anchor.start + len(anchor.pcm) // 4),
    )
    keys = anchor_keys(anchor, source)
    if not keys:
        return ()
    unplaced: list[WordRead] = []
    donors: list[tuple[WordRead, int]] = []
    seen: set[int] = set()
    for block in blocks:
        cancel.check()
        if (
            not block.fresh
            or block.acquisition_id is None
            or block.acquisition_id in seen
        ):
            continue
        seen.add(block.acquisition_id)
        read = word_read(block, 0)
        if any(
            locate_word_fragment(
                read, key, coordinate - block.start * FRAMES_PER_SECTOR * 2, cancel
            )
            is not None
            for coordinate, key in keys
        ):
            # Require the complete anchor to be unique in the original packet.
            # Partial keys still place ordinary reads, but cannot authorize this
            # exception to competing-anchor detection.
            position = find_word_fragment(read.pcm, anchor.pcm, cancel)
            nominal = anchor.start * 2 - block.start * FRAMES_PER_SECTOR * 2
            if (
                position is not None
                and abs(position - nominal) <= SEARCH_WORDS
                and not any(read.flags[position : position + len(anchor.pcm) // 2])
            ):
                donors.append((read, position))
            continue
        unplaced.append(read)

    if len(unplaced) < required:
        return ()

    words = len(anchor.pcm) // 2
    unresolved = []
    for read in unplaced:
        first = anchor.start * 2 - read.read_start * FRAMES_PER_SECTOR * 2
        if not 0 <= first <= read.words - words:
            unresolved.append(read)
            continue
        key = read.pcm[first * 2 : (first + words) * 2]
        if not _outside_anchor(
            read, first, key, anchor, donors, required, len(blocks), cancel
        ):
            unresolved.append(read)
    unplaced = unresolved
    if len(unplaced) < required:
        return ()

    attempted: set[bytes] = set()
    for seed in unplaced:
        cancel.check()
        first = anchor.start * 2 - seed.read_start * FRAMES_PER_SECTOR * 2
        if first < 0 or first + words > seed.words:
            continue
        if any(seed.flags[first : first + words]):
            continue
        key = seed.pcm[first * 2 : (first + words) * 2]
        if key in attempted or key == key[:4] * (len(key) // 4):
            continue

        # A full repeated passage can appear unique only because it fills the
        # packet. Require positional identity at the ordinary fragment sizes.
        rival_keys = anchor_keys(Anchor(anchor.start, key), source)
        if not any(
            locate_word_fragment(
                seed,
                fragment,
                coordinate - seed.read_start * FRAMES_PER_SECTOR * 2,
                cancel,
            )
            == coordinate - seed.read_start * FRAMES_PER_SECTOR * 2
            for coordinate, fragment in rival_keys
        ):
            continue
        attempted.add(key)

        supporters = []
        for read in unplaced:
            cancel.check()
            nominal = anchor.start * 2 - read.read_start * FRAMES_PER_SECTOR * 2
            if locate_word_fragment(read, key, nominal, cancel) is not None:
                supporters.append(read.acquisition_id)
        if len(supporters) >= required:
            return tuple(supporters)
    return ()
