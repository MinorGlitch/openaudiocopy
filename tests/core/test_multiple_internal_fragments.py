"""Separate original islands remain useful after the first internal search."""

import random

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.secure.reconstruction import reconstruct
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
)


@pytest.mark.parametrize("seed", [472991, 5193, 8201])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    "islands",
    [((300, 400), (900, 1000)), ((200, 264), (500, 564), (900, 964))],
)
def test_later_internal_islands_supply_the_required_original_frames(
    seed: int, reverse: bool, islands: tuple[tuple[int, int], ...]
) -> None:
    rng = random.Random(seed)
    words = 1400
    pcm = rng.randbytes(words * 2)
    changed = bytearray(rng.randbytes(words * 2))
    for first, end in ((0, 100), *islands):
        changed[first * 2 : end * 2] = pcm[first * 2 : end * 2]

    masks = bytearray(words // 2)
    for first, end in islands:
        masks[first // 2 : end // 2] = bytes([15]) * ((end - first) // 2)
    originals = tuple(
        ReadBlock(
            media_id="multiple-original-islands",
            start=SectorAddress(0),
            pcm=pcm,
            acquisition_id=index + 1,
            fresh=True,
            c2_masks=bytes(masks) if index < 10 else bytes(words // 2),
        )
        for index in range(15)
    ) + (
        ReadBlock(
            media_id="multiple-original-islands",
            start=SectorAddress(0),
            pcm=bytes(changed),
            acquisition_id=16,
            fresh=True,
            c2_masks=bytes(words // 2),
        ),
    )
    blocks = list(originals)
    if reverse:
        blocks.reverse()
    before = tuple(blocks)
    wanted = SampleRange(SampleFramePosition(0), SampleFramePosition(588))

    result = reconstruct(blocks, wanted, None, 6, CancellationToken())

    assert result.agreement.pcm == pcm[: wanted.frames * 4]
    assert tuple(blocks) == before
    for first, end in islands:
        for frame in range(first // 2, end // 2):
            span = next(
                s for s in result.sources if s.source.start <= frame < s.source.end
            )
            assert {s.acquisition_id for s in span.observations} == set(range(11, 17))
            for source in span.observations:
                offset = (source.word_offset + (frame - span.source.start) * 2) * 2
                assert (
                    originals[source.acquisition_id - 1].pcm[offset : offset + 4]
                    == pcm[frame * 4 : (frame + 1) * 4]
                )
