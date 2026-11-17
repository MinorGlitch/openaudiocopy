"""A C2 warning excludes samples and anchors, not every clean part of a read."""

import random

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.secure.fragments import WordRead
from openaudiocopy.core.extraction.secure.reconstruction import reconstruct
from openaudiocopy.core.extraction.secure.templates import rank_alternate_templates
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
)


@pytest.mark.parametrize("seed", [166, 304, 310])
def test_clean_parts_of_flagged_originals_can_supply_reconstruction_templates(
    seed: int,
) -> None:
    rng = random.Random(seed + 72310)
    frames = 2352
    expected = rng.randbytes((frames + 20) * 4)
    reads = []
    for index in range(16):
        pcm = bytearray(expected[: frames * 4])
        flags = bytearray(frames)
        for frame in rng.sample(range(100, frames - 100), 35):
            pcm[frame * 4] ^= 0x45
            flags[frame - 1 : frame + 2] = b"\x0f" * 3
        reads.append(
            ReadBlock(
                media_id="partial-c2-template",
                start=SectorAddress(0),
                pcm=bytes(pcm),
                acquisition_id=index + 1,
                fresh=True,
                c2_masks=bytes(flags),
            )
        )
    originals = tuple(reads)
    wanted = SampleRange(SampleFramePosition(0), SampleFramePosition(frames - 400))

    result = reconstruct(reads, wanted, None, 6, CancellationToken())

    assert result.agreement.pcm == expected[: wanted.frames * 4]
    assert tuple(reads) == originals


def test_equal_pcm_with_different_c2_maps_remains_distinct_for_template_selection() -> (
    None
):
    pcm = random.Random(88429).randbytes(96 * 2)
    changed = bytes([pcm[0] ^ 0x55]) + pcm[1:]
    reads = (
        WordRead(1, 0, 0, changed, bytes(96)),
        WordRead(2, 0, 0, pcm, bytes([1]) * 32 + bytes(64)),
        *(WordRead(i, 0, 0, pcm, bytes(96)) for i in range(3, 17)),
    )

    selected = rank_alternate_templates(reads, 96, 16, 6, CancellationToken())

    assert [read.acquisition_id for read in selected] == [3, 2]
    assert selected[1].flags == reads[1].flags


def test_flagged_matching_fragments_cannot_make_a_template_eligible() -> None:
    pcm = random.Random(88430).randbytes(96 * 2)
    changed = bytes([pcm[0] ^ 0x55]) + pcm[1:]
    reads = (
        WordRead(1, 0, 0, changed, bytes(96)),
        WordRead(2, 0, 0, pcm, bytes(96)),
        *(WordRead(i, 0, 0, pcm, bytes([1]) * 96) for i in range(3, 17)),
    )

    selected = rank_alternate_templates(reads, 96, 16, 6, CancellationToken())

    assert selected == ()
