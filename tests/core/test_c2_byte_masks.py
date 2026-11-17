"""Measured byte warnings preserve clean words without inventing stereo frames."""

import random
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.secure.frame_sources import select_frames
from openaudiocopy.core.extraction.secure.positions import word_positions
from openaudiocopy.core.extraction.secure.reconstruction import reconstruct
from openaudiocopy.core.extraction.secure.start_alignment import (
    locate_fragment,
    word_read,
)
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.devices.virtual import FaultKind, MemoryPcm, ReadFault, VirtualDrive


@pytest.mark.parametrize("mask", range(16))
@pytest.mark.parametrize("offset", [0, 1])
def test_word_flags_follow_exact_byte_masks_after_cropping(
    mask: int, offset: int
) -> None:
    block = ReadBlock("masks", SectorAddress(0), bytes(8), 1, True, bytes([mask, 0]))

    read = word_read(block, offset)

    expected = bytes([bool(mask & 12), bool(mask & 3), 0, 0])
    assert read.flags == expected[offset:]


def test_fragment_starting_on_clean_right_word_ignores_warning_on_left() -> None:
    pcm = random.Random(22545).randbytes(128)
    block = ReadBlock("masks", SectorAddress(0), pcm, 1, True, bytes([12]) + bytes(31))

    found = locate_fragment(block, pcm[2:66], 1, CancellationToken())

    assert found == 1
    assert locate_fragment(block, pcm[:64], 0, CancellationToken()) is None


def test_clean_channels_from_different_reads_do_not_manufacture_a_stereo_frame() -> (
    None
):
    reads = tuple(
        word_read(
            ReadBlock(
                "masks",
                SectorAddress(0),
                b"\x12\x34\x56\x78",
                index + 1,
                True,
                bytes([12 if index < 8 else 3]),
            ),
            0,
        )
        for index in range(16)
    )
    wanted = SampleRange(SampleFramePosition(0), SampleFramePosition(1))

    agreement, sources = select_frames(
        2,
        [word_positions(0, 2) for _ in reads],
        reads,
        0,
        wanted,
        6,
        CancellationToken(),
    )

    assert agreement.pcm is None
    assert not agreement.confirmed
    assert not sources


def test_virtual_channel_warnings_preserve_placement_through_dense_damage() -> None:
    pcm = random.Random(9241).randbytes(1176 * 4)
    layout = DiscLayout(
        "channel-damage",
        (DiscTrack(1, SectorAddress(0), SectorAddress(2)),),
        SectorAddress(2),
    )
    source = VirtualDrive(
        layout,
        MemoryPcm(pcm),
        faults=tuple(
            ReadFault(
                call=call,
                kind=FaultKind.C2_ERROR,
                corrupt_frames=tuple(range(100, 400)),
                c2_masks=tuple((frame, 12) for frame in range(100, 400)),
            )
            for call in range(1, 10)
        ),
    )
    cancel = CancellationToken()
    with source.open(layout.media_id) as session:
        blocks = [
            session.read(SectorAddress(0), SectorCount(2), cancel, c2=True)
            for _ in range(16)
        ]
    before = tuple(blocks)
    wanted = SampleRange(SampleFramePosition(0), SampleFramePosition(588))

    recovered = reconstruct(blocks, wanted, None, 6, cancel)
    coarsened = [
        replace(block, c2_masks=bytes(15 if mask else 0 for mask in block.c2_masks))
        for block in blocks
        if block.c2_masks is not None
    ]
    discarded_words = reconstruct(coarsened, wanted, None, 6, cancel)

    assert recovered.agreement.pcm == pcm[:2352]
    assert discarded_words.agreement.pcm is None
    assert tuple(blocks) == before
    assert all(len(span.observations) >= 6 for span in recovered.sources)
