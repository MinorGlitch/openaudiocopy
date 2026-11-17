"""Use original samples as expected PCM; every repair read contains damage."""

import random
import struct
from array import array
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.secure import frame_sources, reconstruction
from openaudiocopy.core.extraction.secure.agreement import compare_reads
from openaudiocopy.core.extraction.secure.alignment import Anchor, align_read
from openaudiocopy.core.extraction.secure.fragments import WordRead
from openaudiocopy.core.extraction.secure.reconstruction import reconstruct
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
)

RANDOM = random.Random(75131)
PCM = b"".join(struct.pack("<H", RANDOM.randrange(65536)) for _ in range(16 * 1176))
WANTED = SampleRange(SampleFramePosition(0), SampleFramePosition(588))


@pytest.mark.parametrize("reverse", [False, True])
def test_many_substitutions_do_not_exhaust_the_sample_slip_limit(
    reverse: bool,
) -> None:
    reads = []
    for index in range(16):
        pcm = bytearray(PCM[:7056])
        for word in range(100 + index % 4 * 3, 2700, 96):
            pcm[word * 2] ^= 0x55
        reads.append(
            ReadBlock("substitutions", SectorAddress(0), bytes(pcm), index + 1, True)
        )

    if reverse:
        reads.reverse()
    reads = [replace(read, acquisition_id=i + 1) for i, read in enumerate(reads)]
    cancel = CancellationToken()
    result = reconstruct(reads, WANTED, None, 6, cancel)
    if result.ordering_required:
        agreement = result.agreement
    else:
        candidates = [align_read(read, WANTED, None, 0, cancel) for read in reads]
        assert all(candidate is not None for candidate in candidates)
        agreement = compare_reads(
            [candidate for candidate in candidates if candidate is not None],
            WANTED.frames,
            6,
            cancel,
        )

    assert agreement.pcm == PCM[:2352]


def damaged_read(
    call: int, edits: tuple[tuple[int, int], ...], *, length: int = 3528
) -> ReadBlock:
    # Independent fixture transformation. Positive count drops; negative repeats.
    words = [PCM[index : index + 2] for index in range(0, len(PCM), 2)]

    for index, amount in sorted(edits, reverse=True):
        if amount > 0:
            del words[index : index + amount]
        else:
            words[index:index] = words[index : index - amount]

    data = b"".join(words[:length])

    assert data != PCM[: len(data)]

    return ReadBlock("word-fixture", SectorAddress(0), data, call, True)


@pytest.mark.parametrize("amount", [1, 2, 3, 8, -1, -2, -3, -8])
def test_complementary_damage_without_an_intact_read(amount: int) -> None:
    reads = [
        damaged_read(index + 1, ((100 + (index % 8) * 100, amount),))
        for index in range(16)
    ]
    result = reconstruct(reads, WANTED, None, 6, CancellationToken())

    assert result.ordering_required
    assert result.agreement.pcm == PCM[:2352]
    assert result.sources

    by_id = {read.acquisition_id: read for read in reads}

    for span in result.sources:
        assert len(span.observations) >= 6

        for source in span.observations:
            assert (
                by_id[source.acquisition_id].pcm[
                    source.word_offset * 2 : (
                        source.word_offset + span.source.frames * 2
                    )
                    * 2
                ]
                == PCM[span.source.start * 4 : span.source.end * 4]
            )


def test_multiple_opposite_discontinuities_preserve_channel_phase() -> None:
    reads = [
        damaged_read(index + 1, ((100 + index % 8 * 60, 1), (700 + index % 8 * 60, -3)))
        for index in range(16)
    ]
    result = reconstruct(reads, WANTED, None, 6, CancellationToken())

    assert result.agreement.pcm == PCM[:2352]


def test_unavailable_in_every_read_is_not_invented() -> None:
    reads = [
        damaged_read(index + 1, ((400 + index % 8 * 60, -1),)) for index in range(16)
    ]
    flags = bytearray(len(reads[0].pcm) // 4)
    flags[50] = 0xF
    reads = [replace(read, c2_masks=bytes(flags)) for read in reads]
    result = reconstruct(reads, WANTED, None, 6, CancellationToken())

    assert result.ordering_required
    assert result.agreement.pcm is None
    assert result.agreement.unresolved == (
        SampleRange(SampleFramePosition(50), SampleFramePosition(51)),
    )


def test_previous_anchor_recovers_an_odd_slip_before_requested_audio() -> None:
    reads = [
        damaged_read(index + 1, ((100 + index % 8 * 60, 1),)) for index in range(16)
    ]
    wanted = SampleRange(SampleFramePosition(588), SampleFramePosition(1176))
    anchor = Anchor(SampleFramePosition(0), PCM[:2352])
    result = reconstruct(reads, wanted, anchor, 6, CancellationToken())

    assert result.agreement.pcm == PCM[2352:4704]


def test_ambiguous_edit_order_does_not_choose_a_reference_side() -> None:
    reads = [
        damaged_read(index + 1, ((100, 1 if index < 8 else -1),)) for index in range(16)
    ]
    result = reconstruct(reads, WANTED, None, 6, CancellationToken())

    assert result.ordering_required
    assert result.agreement.pcm is None
    assert result.agreement.unresolved


def test_insufficient_initial_phase_does_not_fall_back_to_positional_voting() -> None:
    reads = [damaged_read(index + 1, ((index % 8, 1),)) for index in range(16)]
    result = reconstruct(reads, WANTED, None, 6, CancellationToken())

    assert result.ordering_required
    assert result.agreement.pcm is None


def test_later_reads_can_resolve_ambiguous_sample_order() -> None:
    reads = [
        damaged_read(index + 1, ((100, 1 if index < 8 else -1),)) for index in range(16)
    ]

    assert (
        reconstruct(reads, WANTED, None, 6, CancellationToken()).agreement.pcm is None
    )

    # These observations contain the disputed audio but are damaged elsewhere.
    reads.extend(
        damaged_read(17 + index, ((400 + index % 8 * 60, 1),)) for index in range(16)
    )

    assert (
        reconstruct(reads, WANTED, None, 6, CancellationToken()).agreement.pcm
        == PCM[:2352]
    )


@pytest.mark.parametrize("seed", range(12))
def test_randomized_complementary_slips_preserve_exact_order(seed: int) -> None:
    rng = random.Random(seed)
    reads = [
        damaged_read(
            index + 1,
            (
                (100 + index % 8 * 60, rng.choice([-3, -1, 1, 3])),
                (700 + index % 8 * 60, rng.choice([-2, -1, 1, 2])),
            ),
        )
        for index in range(16)
    ]
    result = reconstruct(reads, WANTED, None, 6, CancellationToken())

    assert result.agreement.pcm == PCM[:2352]


@pytest.mark.parametrize("reverse", [False, True])
def test_reference_corruption_is_corrected_by_other_original_observations(
    reverse: bool,
) -> None:
    reads = [
        damaged_read(index + 1, ((100 + index % 8 * 100, 1),)) for index in range(16)
    ]
    corrupt = bytearray(reads[0].pcm)
    corrupt[100] ^= 1  # Word 50, outside the coordinate root.
    reads[0] = replace(reads[0], pcm=bytes(corrupt))

    if reverse:
        reads.reverse()

    reads = [
        replace(read, acquisition_id=index + 1) for index, read in enumerate(reads)
    ]
    result = reconstruct(reads, WANTED, None, 6, CancellationToken())

    assert result.agreement.pcm == PCM[:2352]


@pytest.mark.parametrize("reverse", [False, True])
def test_sparse_reference_damage_does_not_hide_an_intact_majority(
    reverse: bool,
) -> None:
    damaged = bytearray(PCM)

    # Every local search window contains damage, although every substitution
    # preserves the sample position. The expected PCM predates all faults.
    for word in range(400, 700, 12):
        damaged[word * 2] ^= 1

    reads: list[ReadBlock] = []

    for index in range(16):
        pcm = PCM
        if index % 3 == 0:
            pcm = bytes(damaged)

        length = (3 - index % 3) * 2352
        reads.append(
            ReadBlock(
                media_id="sparse-reference-damage",
                start=SectorAddress(0),
                pcm=pcm[:length],
                acquisition_id=index + 1,
                fresh=True,
            )
        )

    if reverse:
        reads.reverse()

    reads = [
        replace(read, acquisition_id=index + 1) for index, read in enumerate(reads)
    ]
    result = reconstruct(reads, WANTED, None, 6, CancellationToken())

    assert result.ordering_required
    assert result.agreement.pcm == PCM[:2352]
    assert result.sources


@pytest.mark.parametrize("reverse", [False, True])
def test_eight_original_packet_extensions_complete_the_last_frame(
    reverse: bool,
) -> None:
    reads = [
        damaged_read(
            index + 1, ((100 + index % 8 * 100, -1 if index < 8 else 1),), length=1176
        )
        for index in range(16)
    ]

    if reverse:
        reads.reverse()

    reads = [
        replace(read, acquisition_id=index + 1) for index, read in enumerate(reads)
    ]
    result = reconstruct(reads, WANTED, None, 6, CancellationToken())

    assert result.agreement.pcm == PCM[:2352]
    assert len(result.sources[-1].observations) == 8


def test_per_channel_majorities_do_not_synthesize_a_stereo_frame() -> None:
    reads = [
        damaged_read(index + 1, ((400 + index % 8 * 60, 1),)) for index in range(16)
    ]

    for index in range(12):
        changed = bytearray(reads[index].pcm)
        changed[200 + (2 if index < 6 else 0)] ^= 1
        reads[index] = replace(reads[index], pcm=bytes(changed))

    result = reconstruct(reads, WANTED, None, 6, CancellationToken())

    assert result.agreement.pcm is None
    assert any(span.start <= 50 < span.end for span in result.agreement.unresolved)


def test_repeated_audio_with_competing_shift_placements_stays_unresolved() -> None:
    original = PCM[:200] + b"\x01\x00\x02\x00" * 150 + PCM[800:]
    reads: list[ReadBlock] = []

    for index in range(16):
        offset = (120 + index % 8 * 4) * 2
        data = (
            original[:offset] + original[offset + 2 :]
            if index < 8
            else original[:offset] + original[offset : offset + 2] + original[offset:]
        )[: 2352 * 3]
        reads.append(
            ReadBlock("repeated-fixture", SectorAddress(0), data, index + 1, True)
        )

    result = reconstruct(reads, WANTED, None, 6, CancellationToken())

    assert result.ordering_required
    assert result.agreement.pcm is None


def test_discontinuities_outside_the_search_bound_cannot_use_positional_fallback() -> (
    None
):
    reads = [
        damaged_read(index + 1, ((100 + index % 8 * 100, 65),)) for index in range(16)
    ]
    result = reconstruct(reads, WANTED, None, 6, CancellationToken())

    assert result.ordering_required
    assert result.agreement.pcm is None


@pytest.mark.parametrize("all_left_flagged", [False, True])
@pytest.mark.parametrize("allow_alternative", [False, True])
def test_c2_cannot_hide_an_unaccounted_reference_omission(
    all_left_flagged: bool,
    allow_alternative: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reads = [damaged_read(1, ((200, 1),))]
    reads.extend(
        damaged_read(index + 1, ((400 + index % 8 * 60, -1),)) for index in range(1, 16)
    )
    flags = bytearray(len(reads[0].pcm) // 4)

    if all_left_flagged:
        flags[16:100] = bytes([0xF]) * 84
    else:
        flags[95] = 0xF

    reads[0] = replace(reads[0], c2_masks=bytes(flags))
    if not allow_alternative:
        monkeypatch.setattr(
            reconstruction, "rank_alternate_templates", lambda *args: ()
        )
    result = reconstruct(reads, WANTED, None, 6, CancellationToken())

    if all_left_flagged and not allow_alternative:
        assert result.agreement.pcm is None
        assert result.agreement.unresolved
    else:
        assert result.agreement.pcm == PCM[:2352]

    for span in result.sources:
        for source in span.observations:
            if source.acquisition_id == 1:
                first = source.word_offset // 2
                last = (source.word_offset + span.source.frames * 2 + 1) // 2
                assert not any(flags[first:last])


def test_source_locations_limit_preserves_earlier_unresolved_intervals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(frame_sources, "MAX_SOURCE_SPANS", 1)
    reads = tuple(
        WordRead(
            index,
            0,
            0,
            PCM[:16],
            bytes([1, 1, 0, 0, int(index < 2), int(index < 2), 0, 0]),
        )
        for index in range(8)
    )
    outcome, source_spans = frame_sources.select_frames(
        8,
        [array("i", range(8)) for _ in reads],
        reads,
        0,
        SampleRange(SampleFramePosition(0), SampleFramePosition(4)),
        6,
        CancellationToken(),
    )

    assert outcome.pcm is None
    assert len(outcome.confirmed) == 1
    assert outcome.confirmed[0].start == 1
    assert outcome.confirmed[0].pcm == PCM[4:8]
    assert len(source_spans) == 1
    assert source_spans[0].source == SampleRange(
        SampleFramePosition(1), SampleFramePosition(2)
    )
    assert {source.acquisition_id for source in source_spans[0].observations} == set(
        range(8)
    )
    assert all(source.word_offset == 2 for source in source_spans[0].observations)
    assert outcome.unresolved == (
        SampleRange(SampleFramePosition(0), SampleFramePosition(1)),
        SampleRange(SampleFramePosition(2), SampleFramePosition(4)),
    )
