"""A known bad channel makes its entire original stereo frame unusable."""

from array import array

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.secure.fragments import (
    UNKNOWN,
    PairMapping,
    WordRead,
)
from openaudiocopy.core.extraction.secure.frame_sources import select_frames
from openaudiocopy.core.extraction.secure.word_order import order_words
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange


@pytest.mark.parametrize("marked", [False, True])
@pytest.mark.parametrize("unplaced_reads", [0, 6])
def test_known_c2_channel_excludes_a_partially_placed_stereo_frame(
    marked: bool,
    unplaced_reads: int,
) -> None:
    expected = b"\x01\x11\x02\x22"
    reads = []
    mappings = []

    for index in range(26):
        if index < 6:
            pcm, flags, positions = expected, bytes(2), [0, 1]
        elif index < 16:
            pcm = b"\x05\x55\x06\x66"
            flags = bytes([int(marked)]) * 2
            positions = [0, UNKNOWN] if index < 11 else [UNKNOWN, 1]
        else:
            # These reads establish order without supplying usable audio.
            pcm, flags, positions = b"\x07\x77\x08\x88", b"\x01\x01", [0, 1]

        reads.append(
            WordRead(
                acquisition_id=index + 1,
                read_start=0,
                word_offset=0,
                pcm=pcm,
                flags=flags,
            ),
        )
        mappings.append(PairMapping(array("i", positions), {}, 0))

    cancel = CancellationToken()
    originals = tuple(reads)
    count, origins = order_words(
        originals,
        mappings,
        end=2,
        required=6,
        cancel=cancel,
        unplaced_reads=unplaced_reads,
    )
    assert count == 2

    result, sources = select_frames(
        count,
        origins,
        originals,
        first=0,
        wanted=SampleRange(SampleFramePosition(0), SampleFramePosition(1)),
        required=6,
        cancel=cancel,
        unplaced_reads=unplaced_reads,
    )

    if marked and not unplaced_reads:
        assert result.pcm == expected
        assert sources
    else:
        assert result.pcm is None
        assert result.unresolved
