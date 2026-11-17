"""Fill only a single original position after the output slots are ordered."""

import random
from array import array
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.secure import frame_sources
from openaudiocopy.core.extraction.secure.fragments import (
    DELETED,
    UNAVAILABLE,
    UNKNOWN,
    WordRead,
)
from openaudiocopy.core.extraction.secure.reader import SecureReader
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.recovery import RecoveryQuality, SecureSettings
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.devices.virtual import FaultKind, MemoryPcm, ReadFault, VirtualDrive


def scalar_positions(word_count: int, origins: list[array[int]]) -> list[array[int]]:
    result = [array("i", row) for row in origins]
    for before, after in zip(origins, result, strict=True):
        for index in range(1, min(word_count, len(before)) - 1):
            if (
                before[index] == UNKNOWN
                and before[index - 1] >= 0
                and before[index + 1] == before[index - 1] + 2
            ):
                after[index] = before[index - 1] + 1
    return result


@pytest.mark.parametrize("seed", range(12))
@pytest.mark.parametrize("words", [0, 2, 8191, 8192, 8193, 96000])
def test_bounded_scans_match_frozen_scalar_positions(seed: int, words: int) -> None:
    rng = random.Random(seed)
    origin = array("i", range(words))
    for _ in range(min(300, words)):
        origin[rng.randrange(words)] = rng.choice((UNKNOWN, DELETED, UNAVAILABLE))
    before = array("i", origin)
    origins = [origin]

    result = frame_sources._complete_isolated_words(words, origins, CancellationToken())

    assert result == scalar_positions(words, origins)
    assert origin == before


@pytest.mark.parametrize(
    "values",
    [
        [UNKNOWN, 1, 2],
        [0, 1, UNKNOWN],
        [0, UNKNOWN, UNKNOWN, 3],
        [0, UNKNOWN, 3],
        [0, UNKNOWN, 0],
        [DELETED, UNKNOWN, 1],
        [UNAVAILABLE, UNKNOWN, 1],
        [0, DELETED, 2],
        [0, UNAVAILABLE, 2],
    ],
)
def test_edges_multiple_gaps_and_other_states_stay_unchanged(values: list[int]) -> None:
    origins = [array("i", values)]
    result = frame_sources._complete_isolated_words(
        len(values), origins, CancellationToken()
    )
    assert result is origins


def test_unordered_tail_cannot_supply_a_neighbor() -> None:
    origins = [array("i", [0, UNKNOWN, 2])]
    assert (
        frame_sources._complete_isolated_words(2, origins, CancellationToken())
        is origins
    )


def test_cancellation_interrupts_a_later_scan_chunk() -> None:
    class CancelDuringScan(CancellationToken):
        checks = 0

        def check(self) -> None:
            self.checks += 1
            if self.checks == 3:
                self.cancel()
            super().check()

    original = array("i", range(20000))
    original[2] = UNKNOWN
    before = array("i", original)
    with pytest.raises(JobCancelled):
        frame_sources._complete_isolated_words(20000, [original], CancelDuringScan())
    assert original == before


@pytest.mark.parametrize("flagged", [False, True])
@pytest.mark.parametrize("unplaced", [0, 6])
def test_added_position_keeps_c2_and_unknown_read_thresholds(
    flagged: bool, unplaced: int
) -> None:
    pcm = random.Random(971).randbytes(16)
    reads = tuple(WordRead(i + 1, 0, 0, pcm, bytes(8)) for i in range(6))
    if flagged:
        reads = (replace(reads[0], flags=b"\0\0\1\1\0\0\0\0"), *reads[1:])
    origins = [array("i", [0, 1, UNKNOWN, 3, 4, 5, 6, 7]) for _ in reads]
    before = [array("i", row) for row in origins]
    wanted = SampleRange(SampleFramePosition(1), SampleFramePosition(2))

    agreement, sources = frame_sources.select_frames(
        8, origins, reads, 2, wanted, 6, CancellationToken(), unplaced_reads=unplaced
    )

    assert origins == before
    if unplaced:
        assert agreement.pcm is None
        assert not sources
    else:
        assert agreement.pcm == pcm[4:8]
        assert len(sources) == 1
        assert len(sources[0].observations) == (5 if flagged else 6)
        assert {source.word_offset for source in sources[0].observations} == {2}


def test_virtual_reader_recovers_dense_c2_damage_from_intact_originals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected = random.Random(463818).randbytes(12 * 2352)
    layout = DiscLayout(
        media_id="isolated-c2-positions",
        tracks=(DiscTrack(1, SectorAddress(0), SectorAddress(12)),),
        lead_out=SectorAddress(12),
    )
    damaged = tuple(range(187, 500, 12))
    drive = VirtualDrive(
        layout,
        MemoryPcm(expected),
        faults=tuple(
            ReadFault(
                call=call,
                kind=FaultKind.C2_ERROR,
                c2_masks=tuple((frame, 0xF) for frame in damaged),
                disc_relative=True,
            )
            for call in range(1, 11)
        ),
    )
    with drive.open(layout.media_id) as session:
        original_read = session.read

        def damaged_right_channel(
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
            pcm = bytearray(block.pcm)
            for frame, marked in enumerate(block.c2_masks or ()):
                if marked:
                    pcm[frame * 4 + 2] ^= 0x4B
            return replace(block, pcm=bytes(pcm))

        monkeypatch.setattr(session, "read", damaged_right_channel)
        reader = SecureReader(
            session,
            drive.info,
            SampleRange(SampleFramePosition(0), SampleFramePosition(12 * 588)),
            SecureSettings(
                quality=RecoveryQuality.LOW,
                align_reads=False,
                use_c2=True,
            ),
        )
        result = reader.read(SectorAddress(0), SectorCount(1), CancellationToken())

    assert result.pcm == expected[:2352]
    # Ten C2-marked responses are followed by three intact, agreeing reads.
    # The ordinary early comparison need not spend the rest of the round.
    assert reader.report.attempts == reader.report.independent_reads == 13
    for frame in damaged:
        source = next(
            span
            for span in reader.report.reconstructed_spans
            if span.source.start <= frame < span.source.end
        )
        assert {item.acquisition_id for item in source.observations} == set(
            range(11, 14)
        )
