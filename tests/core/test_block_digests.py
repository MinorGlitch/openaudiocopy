"""Locating where two passes differ by digests of fixed blocks of the disc."""

import random

from openaudiocopy.core.extraction.block_digests import (
    COMPARISON_FRAMES,
    BlockDigests,
    differing_ranges,
)
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange

FRAME_BYTES = 4


def audio(frames: int, seed: int = 1) -> bytes:
    return random.Random(seed).randbytes(frames * FRAME_BYTES)


def digests(start: int, pcm: bytes, pieces: list[int]) -> dict[SampleRange, bytes]:
    """Feed audio from a source frame in pieces of the given frame counts."""
    collected = BlockDigests()
    position = start
    offset = 0
    for frames in pieces:
        collected.update(
            SampleFramePosition(position),
            pcm[offset : offset + frames * FRAME_BYTES],
        )
        position += frames
        offset += frames * FRAME_BYTES
    return collected.result()


def block(first: int, last: int) -> SampleRange:
    return SampleRange(
        SampleFramePosition(first * COMPARISON_FRAMES),
        SampleFramePosition(last * COMPARISON_FRAMES),
    )


def changed(pcm: bytes, frame: int) -> bytes:
    data = bytearray(pcm)
    data[frame * FRAME_BYTES] ^= 0x01
    return bytes(data)


def test_blocks_are_fixed_on_the_disc_whatever_the_read_pieces() -> None:
    # A track that starts part way into a block, as an offset correction or
    # a gap policy makes it, read in pieces of different sizes by each pass.
    start = 3 * COMPARISON_FRAMES - 1000
    pcm = audio(4 * COMPARISON_FRAMES)
    frames = len(pcm) // FRAME_BYTES

    test = digests(start, pcm, [588 * 7] * (frames // (588 * 7)) + [frames % 4116])
    copy = digests(start, pcm, [frames // 3, frames - frames // 3])

    assert list(test) == list(copy)
    assert next(iter(test)) == SampleRange(
        SampleFramePosition(start), SampleFramePosition(3 * COMPARISON_FRAMES)
    )
    assert differing_ranges(test, copy) == ()


def test_a_differing_frame_marks_its_whole_block() -> None:
    start = 10 * COMPARISON_FRAMES
    pcm = audio(3 * COMPARISON_FRAMES)
    frames = len(pcm) // FRAME_BYTES

    test = digests(start, pcm, [frames])
    copy = digests(start, changed(pcm, COMPARISON_FRAMES + 5), [frames])

    assert differing_ranges(test, copy) == (block(11, 12),)


def test_adjacent_differing_blocks_merge_and_separate_ones_do_not() -> None:
    start = 0
    pcm = audio(5 * COMPARISON_FRAMES)
    frames = len(pcm) // FRAME_BYTES
    damaged = pcm
    for frame in (10, COMPARISON_FRAMES + 10, 4 * COMPARISON_FRAMES - 1):
        damaged = changed(damaged, frame)

    test = digests(start, pcm, [frames])
    copy = digests(start, damaged, [frames])

    assert differing_ranges(test, copy) == (block(0, 2), block(3, 4))


def test_blocks_one_pass_covered_differently_are_not_compared() -> None:
    pcm = audio(2 * COMPARISON_FRAMES)
    frames = len(pcm) // FRAME_BYTES

    test = digests(0, pcm, [frames])
    copy = digests(0, changed(pcm, 3)[: (frames - 10) * FRAME_BYTES], [frames - 10])

    # The first block differs; the second was covered only in part by Copy.
    assert differing_ranges(test, copy) == (block(0, 1),)
