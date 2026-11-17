"""Regression cases found by the independent emphasis algorithm review."""

import struct
from collections.abc import Callable

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.encoding import AudioTags
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.pcm.emphasis import DeemphasisFilter
from openaudiocopy.core.pcm.emphasis_tags import regions_from_tags
from openaudiocopy.core.playback.emphasis import stream_audible


@pytest.mark.parametrize("start", [0, 510])
@pytest.mark.parametrize("block_frames", [1, 79, 4096])
def test_adjacent_flagged_intervals_share_playback_history(
    start: int, block_frames: int
) -> None:
    audio = struct.pack("<hh", 18000, -18000) * 1000
    regions = regions_from_tags(
        AudioTags(
            (
                (
                    "OAC_EMPHASIS_RANGES",
                    '[[0,500,"present"],[500,1000,"present"]]',
                ),
            ),
        ),
        frames=1000,
    )

    class Source:
        def stream(
            self,
            ranges: tuple[SampleRange, ...],
            cancel: CancellationToken,
            consume: Callable[[bytes], None],
        ) -> None:
            for requested in ranges:
                for position in range(requested.start, requested.end, block_frames):
                    end = min(position + block_frames, requested.end)
                    consume(audio[position * 4 : end * 4])

    actual = bytearray()
    stream_audible(
        Source(),
        (SampleRange(SampleFramePosition(start), SampleFramePosition(1000)),),
        regions,
        CancellationToken(),
        actual.extend,
    )

    # Splitting a continuous indication in metadata must not add an audible
    # transient, whether playing across the split or seeking just after it.
    expected = DeemphasisFilter().process(audio)[start * 4 :]
    assert actual == expected
