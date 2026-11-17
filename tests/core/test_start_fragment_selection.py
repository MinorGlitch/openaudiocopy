"""A valid starting fragment must not hide additional uniquely placed reads."""

import random
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.secure.alignment import Anchor, Candidate
from openaudiocopy.core.extraction.secure.checks import check_recovery
from openaudiocopy.core.extraction.secure.reader import SecureReader
from openaudiocopy.core.extraction.secure.reconstruction import reconstruct
from openaudiocopy.core.extraction.secure.start_alignment import align_starts
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.recovery import RecoveryQuality, SecureSettings
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive

PCM = random.Random(62035).randbytes(3 * 2352)
WANTED = SampleRange(SampleFramePosition(588), SampleFramePosition(1176))


def observations(*, repeated: bool = False) -> list[ReadBlock]:
    result = []
    for index in range(16):
        data = bytearray(PCM)
        if index >= 9:
            data[(588 + 5) * 4] ^= 0x24
        elif index < 3:
            data[(588 + 10) * 4] ^= 0x48
        if repeated:
            data[(588 + 50) * 4 : (588 + 54) * 4] = data[588 * 4 : 592 * 4]
        result.append(
            ReadBlock(
                media_id="starting-fragment",
                start=SectorAddress(0),
                pcm=bytes(data),
                acquisition_id=index + 1,
                fresh=True,
            )
        )
    return result


@pytest.mark.parametrize("seed", range(4))
def test_shorter_unique_key_places_more_originals_without_changing_positions(
    seed: int,
) -> None:
    blocks = observations()
    random.Random(seed).shuffle(blocks)
    cancel = CancellationToken()

    aligned = align_starts(blocks, WANTED, None, 6, cancel)
    assert aligned is not None
    assert aligned.unplaced_reads == 0
    assert len(aligned.reads) == 16
    assert all(read.word_offset + aligned.wanted_word == 1176 for read in aligned.reads)

    result = check_recovery(
        blocks,
        [Candidate(block.pcm[2352 : 2 * 2352]) for block in blocks],
        WANTED,
        None,
        cancel,
        align_reads=False,
    )
    assert result.agreement.pcm == PCM[2352 : 2 * 2352]


def test_repeated_short_key_does_not_admit_ambiguous_originals() -> None:
    blocks = observations(repeated=True)
    aligned = align_starts(blocks, WANTED, None, 6, CancellationToken())
    assert aligned is not None
    assert aligned.unplaced_reads == 7
    assert {read.acquisition_id for read in aligned.reads} == set(range(1, 10))


def test_c2_warning_cannot_supply_short_starting_key() -> None:
    blocks = observations()
    for index in range(9, 16):
        flags = bytearray(3 * 588)
        flags[588] = 0xF
        blocks[index] = replace(blocks[index], c2_masks=bytes(flags))
    aligned = align_starts(blocks, WANTED, None, 6, CancellationToken())
    assert aligned is not None
    assert aligned.unplaced_reads == 7
    assert {read.acquisition_id for read in aligned.reads} == set(range(1, 10))


def test_more_damaged_preceding_context_cannot_displace_a_usable_anchor() -> None:
    blocks = []
    for index in range(16):
        data = bytearray(PCM)
        data[56 * 2 : 1144 * 2] = random.Random(index + 743).randbytes(1088 * 2)
        if index >= 9:
            data[1144 * 2 : 1176 * 2] = random.Random(index + 899).randbytes(64)
        blocks.append(
            ReadBlock(
                media_id="anchor-context",
                start=SectorAddress(0),
                pcm=bytes(data),
                acquisition_id=index + 1,
                fresh=True,
            )
        )
    anchor = Anchor(SampleFramePosition(0), PCM[:2352])
    cancel = CancellationToken()

    aligned = align_starts(blocks, WANTED, anchor, 6, cancel)
    assert aligned is not None
    assert aligned.wanted_word == 32
    assert len(aligned.reads) == 9
    result = reconstruct(blocks, WANTED, anchor, 6, cancel)
    assert result.agreement.pcm == PCM[2352 : 2 * 2352]


def test_virtual_reader_recovers_within_the_original_low_budget() -> None:
    layout = DiscLayout(
        "starting-fragment",
        (DiscTrack(1, SectorAddress(0), SectorAddress(3)),),
        SectorAddress(3),
    )
    drive = VirtualDrive(layout, MemoryPcm(PCM))
    available = SampleRange(SampleFramePosition(0), SampleFramePosition(3 * 588))
    settings = SecureSettings(quality=RecoveryQuality.LOW, align_reads=False)
    blocks = observations()
    order = [0, 9, 3, 1, 10, 4, 2, 11, 5, 12, 6, 13, 7, 14, 8, 15]
    requests = []

    with drive.open(layout.media_id) as native:

        class Session:
            def __init__(self) -> None:
                self.layout = layout

            def read(
                self,
                start: SectorAddress,
                count: SectorCount,
                cancel: CancellationToken,
                *,
                bypass_cache: bool = False,
                c2: bool = False,
            ) -> ReadBlock:
                block = native.read(
                    start, count, cancel, bypass_cache=bypass_cache, c2=c2
                )
                damaged = blocks[order[len(requests)]]
                requests.append((start, count))
                return replace(
                    block, pcm=damaged.pcm[start * 2352 : (start + count) * 2352]
                )

        reader = SecureReader(Session(), drive.info, available, settings)
        result = reader.read(SectorAddress(1), SectorCount(1), CancellationToken())

    assert result.pcm == PCM[2352 : 2 * 2352]
    assert len(requests) == 16
