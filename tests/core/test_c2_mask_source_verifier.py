"""Independently check C2 masks across an odd-word source frame boundary."""

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.secure.frame_sources import select_frames
from openaudiocopy.core.extraction.secure.positions import word_positions
from openaudiocopy.core.extraction.secure.start_alignment import word_read
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
)


@pytest.mark.parametrize("first_mask", range(16))
@pytest.mark.parametrize("second_mask", range(16))
def test_odd_word_frame_requires_both_original_words_clean(
    first_mask: int, second_mask: int
) -> None:
    reads = tuple(
        word_read(
            ReadBlock(
                media_id="odd-word-masks",
                start=SectorAddress(0),
                pcm=b"abcdefgh",
                acquisition_id=index + 1,
                fresh=True,
                c2_masks=bytes([first_mask, second_mask]),
            ),
            1,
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

    # The output takes the right word from the first physical frame and the
    # left word from the second. Warnings on the unused words are irrelevant.
    if first_mask & 3 or second_mask & 12:
        assert agreement.pcm is None
        assert not agreement.confirmed
        assert not sources
    else:
        assert agreement.pcm == b"cdef"
        assert len(sources) == 1
        assert len(sources[0].observations) == 16
        assert all(item.word_offset == 1 for item in sources[0].observations)
