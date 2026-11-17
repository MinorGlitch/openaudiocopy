"""Extra read context cannot erase unchanged, already ordered prefix evidence."""

import random
from array import array
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.secure.fragments import (
    UNKNOWN,
    PairMapping,
    WordRead,
    map_read,
)
from openaudiocopy.core.extraction.secure.frame_sources import select_frames
from openaudiocopy.core.extraction.secure.read_positions import (
    capture_positions,
    reconcile_positions,
)
from openaudiocopy.core.extraction.secure.start_alignment import word_read
from openaudiocopy.core.extraction.secure.word_order import order_words
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
)

WANTED = SampleRange(SampleFramePosition(0), SampleFramePosition(120))


def _mapped_originals(
    fault: str, boundary: int, width: int = 1
) -> tuple[bytes, list[ReadBlock], tuple[WordRead, ...], list[PairMapping]]:
    expected = random.Random(42781).randbytes(600 * 4)
    blocks = []
    for index in range(16):
        pcm = bytearray(expected)
        if index >= 9:
            for frame in (50, 90):
                pcm[frame * 4] ^= 0x5B
        if index == 15:
            first = boundary * 2
            padding = b"\x55\xaa" * width
            if fault == "omission":
                pcm = pcm[:first] + pcm[first + width * 2 :] + padding
            else:
                pcm = pcm[:first] + padding + pcm[first : -width * 2]
        blocks.append(
            ReadBlock(
                media_id="outside-prefix-slip",
                start=SectorAddress(0),
                pcm=bytes(pcm),
                acquisition_id=index + 1,
                fresh=True,
            )
        )
    reads = tuple(word_read(block, 0) for block in blocks)
    maps = [map_read(reads[0], read, CancellationToken()) for read in reads]
    assert maps[-1].discontinuities == 1
    return expected, blocks, reads, maps


@pytest.mark.parametrize("fault", ["omission", "insertion"])
@pytest.mark.parametrize("boundary", [239, 240, 241, 400])
@pytest.mark.parametrize("width", [1, 3])
def test_actual_later_slips_preserve_only_the_requested_ordered_prefix(
    fault: str, boundary: int, width: int
) -> None:
    _, blocks, reads, maps = _mapped_originals(fault, boundary, width)
    count, origins = order_words(reads, maps, 240, 6, CancellationToken())
    assert count == 240
    frozen = [array("i", origin) for origin in origins]

    captured = capture_positions(
        blocks, reads, maps, count, origins, 0, 240, CancellationToken()
    )

    assert origins == frozen
    assert (captured is not None) == (boundary >= 240)
    if captured is not None:
        assert captured.word_count == 240
        assert all(len(row) == 240 for row in captured.rows.values())
        assert all(list(row) == list(range(240)) for row in captured.rows.values())


@pytest.mark.parametrize("fault", ["omission", "insertion"])
def test_outside_slip_keeps_complementary_original_positions_available(
    fault: str,
) -> None:
    expected, blocks, reads, actual = _mapped_originals(fault, 400)
    snapshots = []
    for acquisition, frame in ((9, 50), (8, 90)):
        maps = [
            replace(mapping, positions=array("i", mapping.positions))
            for mapping in actual
        ]
        maps[acquisition - 1].positions[frame * 2 : frame * 2 + 2] = array(
            "i", [UNKNOWN, UNKNOWN]
        )
        count, origins = order_words(reads, maps, 240, 6, CancellationToken())
        agreement, _ = select_frames(
            count, origins, reads, 0, WANTED, 6, CancellationToken()
        )
        assert sum(part.frames for part in agreement.confirmed) == 119
        snapshot = capture_positions(
            blocks, reads, maps, count, origins, 0, 240, CancellationToken()
        )
        assert snapshot is not None
        snapshots.append(snapshot)

    reconciled = reconcile_positions(
        snapshots[0], snapshots[1], blocks, WANTED, 6, CancellationToken()
    )

    assert reconciled is not None
    agreement, sources, _ = reconciled
    assert agreement.pcm == expected[:480]
    for span in sources:
        assert len({source.acquisition_id for source in span.observations}) >= 6
        for source in span.observations:
            block = blocks[source.acquisition_id - 1]
            assert (
                block.pcm[
                    source.word_offset * 2 : source.word_offset * 2
                    + span.source.frames * 4
                ]
                == expected[span.source.start * 4 : span.source.end * 4]
            )


@pytest.mark.parametrize("reported", [0, 2])
def test_later_slip_does_not_excuse_an_unaccounted_discontinuity(reported: int) -> None:
    _, blocks, reads, maps = _mapped_originals("omission", 400)
    maps[-1] = replace(maps[-1], discontinuities=reported)
    count, origins = order_words(reads, maps, 240, 6, CancellationToken())

    assert (
        capture_positions(
            blocks, reads, maps, count, origins, 0, 240, CancellationToken()
        )
        is None
    )


def test_prefix_capture_cancellation_keeps_original_maps_unchanged() -> None:
    _, blocks, reads, maps = _mapped_originals("omission", 400)
    count, origins = order_words(reads, maps, 240, 6, CancellationToken())
    frozen = [array("i", mapping.positions) for mapping in maps]
    cancel = CancellationToken()
    cancel.cancel()

    with pytest.raises(JobCancelled):
        capture_positions(blocks, reads, maps, count, origins, 0, 240, cancel)

    assert [mapping.positions for mapping in maps] == frozen
