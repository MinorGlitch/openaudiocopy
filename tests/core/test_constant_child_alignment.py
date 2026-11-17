"""Silent child ranges can use bounded following audio from original packets."""

import random
import struct
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.secure.agreement import compare_reads
from openaudiocopy.core.extraction.secure.alignment import align_read
from openaudiocopy.core.extraction.secure.fragments import SYNC_WORDS
from openaudiocopy.core.extraction.secure.reconstruction import reconstruct
from openaudiocopy.core.extraction.secure.start_alignment import (
    SEARCH_WORDS,
    _constant_prefix_keys,
    align_starts,
)
from openaudiocopy.core.models.units import (
    FRAMES_PER_SECTOR,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
)

WANTED = SampleRange(
    SampleFramePosition(10 * FRAMES_PER_SECTOR),
    SampleFramePosition(11 * FRAMES_PER_SECTOR),
)


def _blocks(
    *,
    following_words: int = 26,
    value: int = 0,
    repeated: bool = False,
) -> list[ReadBlock]:
    rng = random.Random(370921)
    words = [rng.randrange(1, 65535) for _ in range(64 * FRAMES_PER_SECTOR * 2)]
    transition = WANTED.end * 2 + following_words
    words[WANTED.start * 2 : transition] = [value] * (transition - WANTED.start * 2)
    if repeated:
        words[transition + 200 : transition + 200 + SYNC_WORDS] = words[
            transition : transition + SYNC_WORDS
        ]
    pcm = struct.pack(f"<{len(words)}H", *words)

    contexts = [(0, 64)] * 12 + [(5, 33)] * 2 + [(9, 3)] * 2
    return [
        ReadBlock(
            media_id="silent-child",
            start=SectorAddress(start),
            pcm=pcm[start * 2352 : (start + count) * 2352],
            acquisition_id=index + 1,
            fresh=True,
        )
        for index, (start, count) in enumerate(contexts)
    ]


@pytest.mark.parametrize("value", [0, 1, 65535])
@pytest.mark.parametrize("reverse", [False, True])
def test_silent_child_uses_original_parent_and_small_packet_context(
    value: int, reverse: bool
) -> None:
    blocks = _blocks(value=value)
    if reverse:
        blocks.reverse()
    original = tuple(blocks)
    cancel = CancellationToken()

    aligned = align_starts(blocks, WANTED, None, 6, cancel)
    assert aligned is not None
    assert aligned.wanted_word == 0 and aligned.unplaced_reads == 0
    assert len(aligned.reads) == len(blocks)
    assert all(
        read.read_start * FRAMES_PER_SECTOR * 2 + read.word_offset == WANTED.start * 2
        for read in aligned.reads
    )

    result = reconstruct(blocks, WANTED, None, 6, cancel)
    if result.ordering_required:
        agreement = result.agreement
    else:
        candidates = [align_read(block, WANTED, None, 0, cancel) for block in blocks]
        agreement = compare_reads(
            [item for item in candidates if item is not None],
            WANTED.frames,
            6,
            cancel,
            unplaced_reads=sum(item is None for item in candidates),
        )
    assert agreement.pcm == value.to_bytes(2, "little") * (WANTED.frames * 2)
    assert tuple(blocks) == original


@pytest.mark.parametrize("support", [6, 8, 9])
@pytest.mark.parametrize("unusable", ["missing", "different", "prefix_c2", "key_c2"])
def test_unusable_following_context_remains_in_the_majority_threshold(
    support: int, unusable: str
) -> None:
    blocks = _blocks()
    for index in range(support, len(blocks)):
        block = blocks[index]
        transition = (WANTED.end - block.start * FRAMES_PER_SECTOR) * 2 + 26
        if unusable == "missing":
            blocks[index] = replace(block, pcm=block.pcm[: transition * 2])
        elif unusable == "different":
            pcm = bytearray(block.pcm)
            pcm[transition * 2] ^= index + 1
            blocks[index] = replace(block, pcm=bytes(pcm))
        else:
            flags = bytearray(len(block.pcm) // 4)
            flagged = (
                transition // 2
                if unusable == "key_c2"
                else WANTED.start - block.start * FRAMES_PER_SECTOR + 100
            )
            flags[flagged] = 0xF
            blocks[index] = replace(block, c2_masks=bytes(flags))

    aligned = align_starts(blocks, WANTED, None, 6, CancellationToken())
    if support <= 8:
        assert aligned is None
    else:
        assert aligned is not None
        assert aligned.unplaced_reads == len(blocks) - support


def test_repeated_following_anchor_does_not_choose_a_silent_child_position() -> None:
    blocks = _blocks(repeated=True)

    assert align_starts(blocks, WANTED, None, 6, CancellationToken()) is None


@pytest.mark.parametrize("beyond", [0, 1, 20000])
def test_complete_following_fragment_must_fit_in_the_bounded_lookahead(
    beyond: int,
) -> None:
    blocks = _blocks(following_words=SEARCH_WORDS - SYNC_WORDS + beyond)
    aligned = align_starts(blocks, WANTED, None, 6, CancellationToken())

    assert (aligned is not None) is (beyond == 0)


def test_cancelled_following_context_search_does_not_produce_an_anchor() -> None:
    cancel = CancellationToken()
    cancel.cancel()

    with pytest.raises(JobCancelled):
        next(_constant_prefix_keys(_blocks(), WANTED, 6, cancel))
