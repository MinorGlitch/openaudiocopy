"""A constant prefix must not place later nonconstant audio by guesswork."""

import random
import struct
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.secure.agreement import ReadAgreement, compare_reads
from openaudiocopy.core.extraction.secure.alignment import align_read
from openaudiocopy.core.extraction.secure.reconstruction import reconstruct
from openaudiocopy.core.extraction.secure.start_alignment import (
    SEARCH_WORDS,
    _constant_prefix_keys,
    align_starts,
)
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
)

WORDS = 3528
PREFIX = 1501
WANTED = SampleRange(SampleFramePosition(0), SampleFramePosition(1176))


def _original(value: int = 0) -> list[int]:
    rng = random.Random(73492)
    return [value] * PREFIX + [rng.randrange(1, 65535) for _ in range(WORDS - PREFIX)]


def _pcm(words: list[int]) -> bytes:
    return struct.pack(f"<{len(words)}H", *words)


def _block(words: list[int], acquisition_id: int) -> ReadBlock:
    return ReadBlock(
        media_id="constant-prefix",
        start=SectorAddress(0),
        pcm=_pcm(words),
        acquisition_id=acquisition_id,
        fresh=True,
    )


def _agreement(blocks: list[ReadBlock]) -> ReadAgreement:
    cancel = CancellationToken()
    result = reconstruct(blocks, WANTED, None, 6, cancel)
    if result.ordering_required:
        return result.agreement

    candidates = [align_read(block, WANTED, None, 0, cancel) for block in blocks]
    return compare_reads(
        [candidate for candidate in candidates if candidate is not None],
        WANTED.frames,
        6,
        cancel,
        unplaced_reads=sum(candidate is None for candidate in candidates),
    )


@pytest.mark.parametrize("value", [0, 1, 65535])
@pytest.mark.parametrize("shift", [-3, -2, -1, 1, 2, 3])
def test_clean_majority_places_audio_after_shifted_constant_onsets(
    value: int,
    shift: int,
) -> None:
    original = _original(value)
    changed = (
        ([value] * shift + original)[:WORDS]
        if shift > 0
        else original[-shift:] + [value] * -shift
    )
    blocks = [
        _block(original if index < 9 else changed, index + 1) for index in range(16)
    ]

    aligned = align_starts(blocks, WANTED, None, 6, CancellationToken())

    assert aligned is not None
    assert aligned.wanted_word == 0
    # Omissions cannot consume context before the beginning of these packets.
    assert aligned.unplaced_reads == (7 if shift < 0 else 0)
    assert _agreement(blocks).pcm == _pcm(original[: WANTED.frames * 2])


@pytest.mark.parametrize("reverse", [False, True])
def test_equal_onset_groups_do_not_choose_a_nonconstant_audio_position(
    reverse: bool,
) -> None:
    original = _original()
    changed = ([0] * 3 + original)[:WORDS]
    blocks = [
        _block(original if index < 8 else changed, index + 1) for index in range(16)
    ]
    if reverse:
        blocks.reverse()

    assert align_starts(blocks, WANTED, None, 6, CancellationToken()) is None
    assert _agreement(blocks).pcm is None


def test_different_constant_stereo_channels_do_not_establish_word_phase() -> None:
    original = _original()
    original[:1500] = [11, 29] * 750
    original[1500] = 11
    blocks = [_block(original, index + 1) for index in range(16)]

    assert align_starts(blocks, WANTED, None, 6, CancellationToken()) is None
    assert _agreement(blocks).pcm is None


@pytest.mark.parametrize("support", [6, 8, 9])
@pytest.mark.parametrize("damaged", ["value", "c2"])
def test_damaged_prefixes_remain_in_the_all_read_threshold(
    support: int,
    damaged: str,
) -> None:
    original = _original()
    blocks = [_block(original, index + 1) for index in range(16)]
    for index in range(support, 16):
        if damaged == "value":
            pcm = bytearray(blocks[index].pcm)
            pcm[(501 + index * 3) * 2] ^= 0x7F
            blocks[index] = replace(blocks[index], pcm=bytes(pcm))
        else:
            flags = bytearray(WORDS // 2)
            flags[250] = 0xF
            blocks[index] = replace(blocks[index], c2_masks=bytes(flags))

    aligned = align_starts(blocks, WANTED, None, 6, CancellationToken())
    if support <= 8:
        assert aligned is None
        assert _agreement(blocks).pcm is None
    else:
        assert aligned is not None
        assert aligned.unplaced_reads == 16 - support
        assert _agreement(blocks).pcm == _pcm(original[: WANTED.frames * 2])


def test_following_key_with_multiple_placements_remains_ambiguous() -> None:
    original = _original()
    original[PREFIX:] = ([11, 29] * WORDS)[: WORDS - PREFIX]
    blocks = [_block(original, index + 1) for index in range(16)]

    assert align_starts(blocks, WANTED, None, 6, CancellationToken()) is None
    assert _agreement(blocks).pcm is None


def test_c2_warning_on_the_odd_word_transition_prevents_placement() -> None:
    original = _original()
    flags = bytearray(WORDS // 2)
    flags[PREFIX // 2] = 0xF
    blocks = [
        replace(_block(original, index + 1), c2_masks=bytes(flags))
        for index in range(16)
    ]

    assert align_starts(blocks, WANTED, None, 6, CancellationToken()) is None
    assert _agreement(blocks).pcm is None


def test_constant_prefix_is_relative_to_the_requested_audio() -> None:
    original = _original()
    rng = random.Random(73501)
    context = [rng.randrange(65536) for _ in range(1176)]
    words = context + original
    blocks = [_block(words, index + 1) for index in range(16)]
    wanted = SampleRange(SampleFramePosition(588), SampleFramePosition(1764))

    aligned = align_starts(blocks, wanted, None, 6, CancellationToken())

    assert aligned is not None
    assert aligned.wanted_word == 0
    assert all(read.word_offset == 1176 for read in aligned.reads)
    assert all(read.pcm.startswith(_pcm(original)) for read in aligned.reads)


def test_a_later_slip_is_not_hidden_by_successful_prefix_placement() -> None:
    original = _original()
    blocks = []
    for index in range(16):
        words = original.copy()
        if index < 8:
            del words[2000]
            words.append(0)
        else:
            words.insert(2000, original[2000])
            words.pop()
        blocks.append(_block(words, index + 1))

    assert align_starts(blocks, WANTED, None, 6, CancellationToken()) is not None
    result = reconstruct(blocks, WANTED, None, 6, CancellationToken())

    assert result.ordering_required
    assert result.agreement.pcm is None
    assert result.agreement.unresolved
    for span in result.agreement.confirmed:
        assert (
            span.pcm == _pcm(original)[span.start * 4 : span.start * 4 + len(span.pcm)]
        )


def test_final_complete_transition_fragment_can_establish_position() -> None:
    rng = random.Random(729)
    original = [0] * (WORDS - 32) + [rng.randrange(1, 65535) for _ in range(32)]
    blocks = [_block(original, index + 1) for index in range(16)]
    wanted = SampleRange(SampleFramePosition(0), SampleFramePosition(WORDS // 2))

    aligned = align_starts(blocks, wanted, None, 6, CancellationToken())

    assert aligned is not None
    assert aligned.wanted_word == 0
    assert aligned.unplaced_reads == 0
    assert all(read.pcm == _pcm(original) for read in aligned.reads)


def test_an_entirely_constant_packet_does_not_supply_a_distinct_key() -> None:
    blocks = [_block([0] * WORDS, index + 1) for index in range(16)]

    assert align_starts(blocks, WANTED, None, 6, CancellationToken()) is None


class _CancelDuringPrefixScan(CancellationToken):
    def __init__(self) -> None:
        super().__init__()
        self.checks = 0

    def check(self) -> None:
        self.checks += 1
        if self.checks == 10:
            self.cancel()
        super().check()


def test_cancellation_interrupts_the_constant_prefix_scan() -> None:
    blocks = [_block(_original(), index + 1) for index in range(16)]
    cancel = _CancelDuringPrefixScan()

    with pytest.raises(JobCancelled):
        next(_constant_prefix_keys(blocks, WANTED, 6, cancel))

    assert cancel.checks == 10


@pytest.mark.parametrize("shift", [SEARCH_WORDS, SEARCH_WORDS + 1])
def test_constant_prefix_does_not_expand_the_placement_search(shift: int) -> None:
    original = _original()
    changed = ([0] * shift + original)[:WORDS]
    blocks = [
        _block(original if index < 9 else changed, index + 1) for index in range(16)
    ]

    aligned = align_starts(blocks, WANTED, None, 6, CancellationToken())

    assert aligned is not None
    assert aligned.unplaced_reads == (0 if shift == SEARCH_WORDS else 7)
