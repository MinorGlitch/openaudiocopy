"""Coordinate bounded reconstruction from fresh original observations."""

from array import array
from collections import Counter
from dataclasses import dataclass

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.models.recovery import ReconstructedSpan
from openaudiocopy.core.models.units import (
    FRAMES_PER_SECTOR,
    SampleFramePosition,
    SampleRange,
)

from .alignment import Anchor
from .consensus import Consensus
from .fragments import PairMapping, map_read
from .placement import place_remaining
from .provenance import prove_frames
from .roots import SEARCH_WORDS, root_reads
from .word_consensus import order_words


@dataclass(frozen=True, slots=True)
class Reconstruction:
    ordering_required: bool
    consensus: Consensus
    provenance: tuple[ReconstructedSpan, ...] = ()


def _constant_window(block: ReadBlock, wanted: SampleRange) -> tuple[int, int] | None:
    start = (wanted.start - block.start * FRAMES_PER_SECTOR) * 4
    end = start + wanted.frames * 4
    if start < 0 or end > len(block.pcm):
        return None
    return max(0, start - SEARCH_WORDS * 2), min(len(block.pcm), end + SEARCH_WORDS * 2)


def _constant_interval(
    blocks: list[ReadBlock],
    wanted: SampleRange,
    cancel: CancellationToken,
) -> bool:
    """Preserve positional voting when every guarded stereo window agrees.

    This existing case still needs the ordinary aligned whole-frame voter and
    its C2 checks. It cannot accept a subset with unknown word placement.
    """
    if not blocks:
        return False
    frame: bytes | None = None
    for block in blocks:
        cancel.check()
        window = _constant_window(block, wanted)
        if window is None:
            return False
        first, last = window
        context = block.pcm[first:last]
        if not context:
            return False
        if frame is None:
            frame = context[:4]
        if context != frame * (len(context) // 4):
            return False
    return True


def _constant_consensus(
    blocks: list[ReadBlock],
    wanted: SampleRange,
    required: int,
    cancel: CancellationToken,
) -> Consensus | None:
    """Prove constant audio despite missing coordinates in damaged observations.

    A clean window must have the same sample at every possible word placement,
    including either stereo channel phase. Nonconstant and C2-warned windows
    remain unknown evidence in the majority threshold. They cannot select PCM.
    """
    counts: Counter[bytes] = Counter()
    for block in blocks:
        cancel.check()
        window = _constant_window(block, wanted)
        if window is None:
            continue
        first, last = window
        context = block.pcm[first:last]
        if not context:
            continue
        if block.c2_errors is not None and any(block.c2_errors[first // 4 : last // 4]):
            continue

        word = context[:2]
        if context == word * (len(context) // 2):
            counts[word] += 1

    if not counts:
        return None
    word, count = counts.most_common(1)[0]
    if count < required or count * 2 <= len(blocks):
        return None

    return Consensus(word * (wanted.frames * 2), ())


def reconstruct(
    blocks: list[ReadBlock],
    wanted: SampleRange,
    anchor: Anchor | None,
    required: int,
    cancel: CancellationToken,
) -> Reconstruction:
    unresolved = Consensus(
        None, (SampleRange(SampleFramePosition(0), SampleFramePosition(wanted.frames)),)
    )

    if _constant_interval(blocks, wanted, cancel):
        return Reconstruction(False, unresolved)

    constant = _constant_consensus(blocks, wanted, required, cancel)
    if constant is not None:
        return Reconstruction(True, constant)

    rooted = root_reads(blocks, wanted, anchor, required, cancel)
    if rooted is None:
        # A failed coordinate root must not conceal evidence of internal slips
        # and let the ordinary positional voter accept a shifted suffix.
        return Reconstruction(True, unresolved)

    reads = rooted.reads
    maps = [PairMapping(array("i", range(reads[0].words)), {}, 0)]
    maps.extend(map_read(reads[0], read, cancel) for read in reads[1:])

    placed = place_remaining(blocks, rooted, maps, wanted, required, cancel)
    reads, maps = placed.reads, placed.maps

    coordinate = int(wanted.start) * 2 - rooted.wanted_word
    ordering_required = (
        rooted.unplaced_reads > 0
        or any(mapping.discontinuities or mapping.ambiguous for mapping in maps)
        or any(
            read.read_start * FRAMES_PER_SECTOR * 2 + read.word_offset != coordinate
            for read in reads
        )
    )
    if not ordering_required:
        return Reconstruction(False, unresolved)

    end = rooted.wanted_word + wanted.frames * 2
    word_count, origins = order_words(
        reads,
        maps,
        end,
        required,
        cancel,
        unplaced_reads=placed.unplaced_reads,
    )

    consensus, provenance = prove_frames(
        word_count,
        origins,
        reads,
        rooted.wanted_word,
        wanted,
        required,
        cancel,
        unplaced_reads=placed.unplaced_reads,
    )

    return Reconstruction(True, consensus, provenance)
