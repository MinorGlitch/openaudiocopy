"""Establish a single slot's length without selecting its unknown sample."""

import random
from array import array
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.secure.fragments import (
    DELETED,
    UNAVAILABLE,
    UNKNOWN,
    PairMapping,
    WordRead,
)
from openaudiocopy.core.extraction.secure.frame_sources import select_frames
from openaudiocopy.core.extraction.secure.reader import SecureReader
from openaudiocopy.core.extraction.secure.reconstruction import reconstruct
from openaudiocopy.core.extraction.secure.word_order import order_words
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.recovery import RecoveryQuality, SecureSettings
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive


def original_rows(
    clean: int = 6, *, flagged: bool = True
) -> tuple[bytes, tuple[WordRead, ...], list[PairMapping]]:
    pcm = random.Random(2951).randbytes(160)
    reads = []
    maps = []
    for index in range(16):
        audio = bytearray(pcm)
        flags = bytearray(80)
        positions = array("i", range(80))
        if index >= clean:
            audio[28] ^= 0x55
            flags[14] = flagged
            positions[14] = UNKNOWN
        reads.append(WordRead(index + 1, 0, 0, bytes(audio), bytes(flags)))
        maps.append(PairMapping(positions, {}, 0))
    return pcm, tuple(reads), maps


def test_single_word_presence_reaches_existing_c2_and_frame_checks() -> None:
    expected, reads, maps = original_rows()
    before = [array("i", mapping.positions) for mapping in maps]
    cancel = CancellationToken()

    count, origins = order_words(reads, maps, 80, 6, cancel)

    assert count == 80
    assert all(origin[14] == UNKNOWN for origin in origins[6:])
    assert [mapping.positions for mapping in maps] == before
    wanted = SampleRange(SampleFramePosition(0), SampleFramePosition(40))
    agreement, sources = select_frames(count, origins, reads, 0, wanted, 6, cancel)

    assert agreement.pcm == expected
    assert all(origin[14] == UNKNOWN for origin in origins[6:])
    at_changed_frame = next(
        span for span in sources if span.source.start <= 7 < span.source.end
    )
    assert {item.acquisition_id for item in at_changed_frame.observations} == set(
        range(1, 7)
    )


def test_established_length_does_not_resolve_a_sample_value_tie() -> None:
    expected, reads, maps = original_rows(clean=8, flagged=False)
    cancel = CancellationToken()
    count, origins = order_words(reads, maps, 80, 6, cancel)
    wanted = SampleRange(SampleFramePosition(0), SampleFramePosition(40))
    agreement, _ = select_frames(count, origins, reads, 0, wanted, 6, cancel)

    assert count == 80
    assert agreement.pcm is None
    assert agreement.unresolved == (
        SampleRange(SampleFramePosition(7), SampleFramePosition(8)),
    )
    for portion in agreement.confirmed:
        assert (
            portion.pcm
            == expected[portion.start * 4 : (portion.start + portion.frames) * 4]
        )


@pytest.mark.parametrize("boundary", [14, 15])
def test_an_adjoining_insertion_prevents_single_slot_presence(boundary: int) -> None:
    _, reads, maps = original_rows()
    maps[0] = replace(maps[0], insertions={boundary: (boundary, 1)})
    count, _ = order_words(reads, maps, 80, 6, CancellationToken())
    assert count == 14


@pytest.mark.parametrize("following", [UNKNOWN, DELETED, UNAVAILABLE, 14, 16])
def test_unresolved_or_different_length_gaps_remain_unordered(following: int) -> None:
    _, reads, maps = original_rows()
    for mapping in maps[6:]:
        mapping.positions[15] = following
    count, _ = order_words(reads, maps, 80, 6, CancellationToken())
    assert count == 14


def test_unplaced_acquisitions_still_count_against_ordering() -> None:
    _, reads, maps = original_rows()
    count, _ = order_words(reads, maps, 80, 6, CancellationToken(), unplaced_reads=16)
    assert count == 0


def test_single_slot_at_packet_end_is_not_inferred() -> None:
    _, reads, maps = original_rows()
    for mapping in maps[6:]:
        mapping.positions[14] = 14
        mapping.positions[-1] = UNKNOWN
    count, _ = order_words(reads, maps, 80, 6, CancellationToken())
    assert count == 79


def dense_substitutions() -> tuple[bytes, list[bytes]]:
    expected = random.Random(334927).randbytes(3528 * 2)
    randomizer = random.Random(5408)
    raw = [bytearray(expected) for _ in range(16)]
    for word in (2, *range(14, 108, 4)):
        if word == 2:
            damaged = list(range(9, 16))
        elif word == 14:
            damaged = list(range(5))
        else:
            damaged = randomizer.sample(range(16), 3)
        for index in damaged:
            raw[index][word * 2] ^= 0x55
    return expected, [bytes(pcm) for pcm in raw]


def test_dense_substitutions_preserve_correct_original_frames() -> None:
    expected, raw = dense_substitutions()
    blocks = [
        ReadBlock("single-slot-ordering", SectorAddress(0), bytes(pcm), index + 1, True)
        for index, pcm in enumerate(raw)
    ]
    wanted = SampleRange(SampleFramePosition(0), SampleFramePosition(588))

    result = reconstruct(blocks, wanted, None, 6, CancellationToken())

    assert sum(span.frames for span in result.agreement.unresolved) <= 2
    for portion in result.agreement.confirmed:
        assert (
            portion.pcm
            == expected[portion.start * 4 : (portion.start + portion.frames) * 4]
        )
    for span in result.sources:
        assert (
            len({item.acquisition_id for item in span.observations}) > len(blocks) / 2
        )


def test_virtual_recovery_keeps_supported_audio_after_an_isolated_word(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected, damaged = dense_substitutions()
    layout = DiscLayout(
        "single-slot-virtual",
        (DiscTrack(1, SectorAddress(0), SectorAddress(3)),),
        SectorAddress(3),
    )
    drive = VirtualDrive(layout, MemoryPcm(expected))
    captured: dict[int, ReadBlock] = {}
    cancel = CancellationToken()
    with drive.open(layout.media_id) as session:
        original = session.read

        def read(
            start: SectorAddress,
            count: SectorCount,
            token: CancellationToken,
            *,
            bypass_cache: bool = False,
            c2: bool = False,
        ) -> ReadBlock:
            block = original(start, count, token, bypass_cache=bypass_cache, c2=c2)
            acquisition_id = block.acquisition_id
            assert acquisition_id is not None
            pcm = damaged[len(captured)]
            block = replace(block, pcm=pcm[start * 2352 : (start + count) * 2352])
            captured[acquisition_id] = block
            return block

        monkeypatch.setattr(session, "read", read)
        reader = SecureReader(
            session,
            drive.info,
            SampleRange(SampleFramePosition(0), SampleFramePosition(3 * 588)),
            SecureSettings(quality=RecoveryQuality.LOW, align_reads=False),
        )
        result = reader.read(SectorAddress(0), SectorCount(1), cancel)
        assert result.pcm == expected[:2352]

    assert reader.report.attempts == reader.report.independent_reads == 16
    # Exact islands now establish the remaining positions within the same
    # sixteen acquisitions, even with the drive's varied command lengths.
    assert not reader.report.unresolved_ranges
    assert reader.report.reconstructed_frames == 588
    for span in reader.report.reconstructed_spans:
        assert len({item.acquisition_id for item in span.observations}) >= 9
        for item in span.observations:
            original_pcm = captured[item.acquisition_id].pcm
            first = item.word_offset * 2
            assert (
                original_pcm[first : first + span.source.frames * 4]
                == expected[span.source.start * 4 : span.source.end * 4]
            )
