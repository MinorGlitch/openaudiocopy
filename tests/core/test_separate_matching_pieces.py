"""Dense damage can leave several useful pieces without a long clean run."""

import random
import struct
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.secure.fragments import (
    UNKNOWN,
    WordRead,
    _matching_pieces,
    map_read,
)
from openaudiocopy.core.extraction.secure.reader import SecureReader
from openaudiocopy.core.extraction.secure.reconstruction import reconstruct
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.recovery import RecoveryQuality, SecureSettings
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.devices.virtual import FaultKind, MemoryPcm, ReadFault, VirtualDrive


def _word_read(pcm: bytes) -> WordRead:
    return WordRead(1, 0, 0, pcm, bytes(len(pcm) // 2))


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("damage_spacing", [24, 40])
def test_damaged_starts_can_supply_intact_majority_frames(
    reverse: bool, damage_spacing: int
) -> None:
    expected = random.Random(909312).randbytes(3528 * 2)
    blocks = []
    for index in range(16):
        pcm = bytearray(expected)
        if index < 6:
            pcm[421 * 2] ^= 0x5A
        if index >= 9:
            for start in range(0, 700, damage_spacing):
                for word in (start + 1, start + 5, start + 9):
                    pcm[word * 2] ^= 0x55
        blocks.append(
            ReadBlock(
                media_id="separate-matching-pieces",
                start=SectorAddress(0),
                pcm=bytes(pcm),
                acquisition_id=index + 1,
                fresh=True,
            )
        )
    if reverse:
        blocks.reverse()
    originals = tuple(blocks)
    wanted = SampleRange(SampleFramePosition(0), SampleFramePosition(1176))

    result = reconstruct(blocks, wanted, None, 6, CancellationToken())

    # Six observations disagree at frame210. Three clean reads alone cannot
    # establish the majority; the seven with damaged starts must contribute.
    assert result.ordering_required
    assert result.agreement.pcm == expected[: wanted.frames * 4]
    assert tuple(blocks) == originals
    by_id = {block.acquisition_id: block for block in blocks}
    for span in result.sources:
        assert len({item.acquisition_id for item in span.observations}) > 8
        for item in span.observations:
            first = item.word_offset * 2
            assert (
                by_id[item.acquisition_id].pcm[first : first + span.source.frames * 4]
                == expected[span.source.start * 4 : span.source.end * 4]
            )


def test_overlapping_short_matches_do_not_count_the_same_words_twice() -> None:
    original = _word_read(random.Random(10171).randbytes(300 * 2))
    changed = bytearray(bytes([0xFF]) * len(original.pcm))
    changed[20 * 2 : 47 * 2] = original.pcm[20 * 2 : 47 * 2]
    observed = _word_read(bytes(changed))

    assert not _matching_pieces(original, observed, 0, 0, CancellationToken())

    changed[80 * 2 : 107 * 2] = original.pcm[80 * 2 : 107 * 2]
    observed = _word_read(bytes(changed))
    assert _matching_pieces(original, observed, 0, 0, CancellationToken())

    flags = bytearray(observed.flags)
    flags[80:107] = bytes([1]) * 27
    flagged = replace(observed, flags=bytes(flags))
    assert not _matching_pieces(original, flagged, 0, 0, CancellationToken())

    # A second placement contradicts the unchanged offset, even if the two
    # original pieces would otherwise supply enough clean matching words.
    changed[110 * 2 : 126 * 2] = original.pcm[20 * 2 : 36 * 2]
    repeated = _word_read(bytes(changed))
    assert not _matching_pieces(original, repeated, 0, 0, CancellationToken())


def test_separate_pieces_leave_replacement_interiors_unknown() -> None:
    original = _word_read(random.Random(31072).randbytes(500 * 2))
    changed = bytearray(original.pcm)
    for word in range(100, 400, 24):
        changed[word * 2] ^= 0x55
    observed = _word_read(bytes(changed))

    mapped = map_read(original, observed, CancellationToken())

    assert mapped.ambiguous  # These gaps must never reach positional voting.
    assert mapped.positions[100] == UNKNOWN
    assert mapped.positions[101] == 101
    assert not mapped.discontinuities
    assert not mapped.insertions


def test_compensated_slips_cannot_bypass_ordering_after_shorter_matches() -> None:
    words = [random.Random(15 + index).randrange(65536) for index in range(3528)]
    expected = struct.pack(f"<{len(words)}H", *words)
    blocks = []
    for index in range(16):
        observed = words.copy()
        if index >= 7:
            observed[200:212] = observed[202:212] + observed[210:212]
            for word in range(176 + index % 3, 520, 24):
                observed[word] ^= 0x55
        blocks.append(
            ReadBlock(
                media_id="compensated-slips",
                start=SectorAddress(0),
                pcm=struct.pack(f"<{len(observed)}H", *observed),
                acquisition_id=index + 1,
                fresh=True,
            )
        )
    wanted = SampleRange(SampleFramePosition(0), SampleFramePosition(588))

    result = reconstruct(blocks, wanted, None, 6, CancellationToken())

    assert result.ordering_required
    assert result.agreement.pcm is None
    for part in result.agreement.confirmed:
        assert part.pcm == expected[part.start * 4 : (part.start + part.frames) * 4]


def test_short_piece_search_remains_cancellable() -> None:
    original = _word_read(random.Random(91901).randbytes(300 * 2))
    cancel = CancellationToken()
    cancel.cancel()

    with pytest.raises(JobCancelled):
        _matching_pieces(original, original, 0, 0, cancel)


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("damage_spacing", [24, 40])
def test_virtual_reader_recovers_dense_damage_within_the_same_budget(
    reverse: bool, damage_spacing: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    expected = random.Random(909312).randbytes(12 * 2352)
    layout = DiscLayout(
        media_id="separate-matching-pieces",
        tracks=(DiscTrack(1, SectorAddress(0), SectorAddress(12)),),
        lead_out=SectorAddress(12),
    )
    order = (0, 9, 6, 1, 10, 7, 2, 11, 8, 3, 12, 4, 13, 5, 14, 15)
    if reverse:
        order = tuple(reversed(order))
    faults = []
    for call, index in enumerate(order, 1):
        if index < 6:
            positions = (210,)
        elif index >= 9:
            positions = tuple(
                (start + offset) // 2
                for start in range(0, 700, damage_spacing)
                for offset in (2, 6, 10)
            )
        else:
            continue
        faults.append(
            ReadFault(
                call=call,
                kind=FaultKind.CORRUPT,
                corrupt_frames=positions,
                c2_masks=((500, 0xF),) if call == 1 else (),
                disc_relative=True,
            )
        )
    drive = VirtualDrive(layout, MemoryPcm(expected), faults=tuple(faults))
    captured = []

    with drive.open(layout.media_id) as session:
        original_read = session.read

        def record(
            start: SectorAddress,
            count: SectorCount,
            cancel: CancellationToken,
            *,
            bypass_cache: bool = False,
            c2: bool = False,
        ) -> ReadBlock:
            block = original_read(
                start, count, cancel, bypass_cache=bypass_cache, c2=c2
            )
            captured.append(block)
            return block

        monkeypatch.setattr(session, "read", record)
        reader = SecureReader(
            session,
            drive.info,
            SampleRange(SampleFramePosition(0), SampleFramePosition(12 * 588)),
            SecureSettings(quality=RecoveryQuality.LOW, align_reads=False, use_c2=True),
        )
        result = reader.read(SectorAddress(0), SectorCount(1), CancellationToken())

    assert result.pcm == expected[:2352]
    assert reader.report.attempts == reader.report.independent_reads == 16
    assert len(captured) == 16
    assert reader.report.reconstructed_spans
    originals = {block.acquisition_id: block for block in captured}
    for span in reader.report.reconstructed_spans:
        assert len({item.acquisition_id for item in span.observations}) > 8
        for item in span.observations:
            first = item.word_offset * 2
            assert (
                originals[item.acquisition_id].pcm[
                    first : first + span.source.frames * 4
                ]
                == expected[span.source.start * 4 : span.source.end * 4]
            )
