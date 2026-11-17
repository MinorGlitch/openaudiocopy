"""Late fragment admission through actual virtual commands and ordinary recovery."""

import random

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.secure.alignment import Anchor, align_read
from openaudiocopy.core.extraction.secure.checks import check_recovery
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.units import (
    SampleFrameCount,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.demo.audio import AlbumPcm
from openaudiocopy.devices.virtual import FaultKind, ReadFault, VirtualDrive


class FragmentPcm:
    """Generate bounded repeated passages inside otherwise distinct packets."""

    def __init__(self, layout: DiscLayout) -> None:
        self.background = AlbumPcm(layout)
        self.truth = random.Random(77402).randbytes(2940 * 4)
        self.patches = [(0, self.truth)]
        self.patches.extend(
            (
                (10 + 12 * index) * 588 + 2500 + index,
                self.truth[: (2940 if index < 2 else 800) * 4],
            )
            for index in range(7)
        )

    def read(self, start: SampleFramePosition, count: SampleFrameCount) -> bytes:
        pcm = bytearray(self.background.read(start, count))
        for position, patch in self.patches:
            first = max(start, position)
            end = min(start + count, position + len(patch) // 4)
            if first < end:
                pcm[(first - start) * 4 : (end - start) * 4] = patch[
                    (first - position) * 4 : (end - position) * 4
                ]
        return bytes(pcm)


@pytest.mark.parametrize("late_c2", [False, True])
def test_later_confirmed_fragment_places_a_real_virtual_original(late_c2: bool) -> None:
    layout = DiscLayout(
        "confirmed-fragment-demo",
        (DiscTrack(1, SectorAddress(0), SectorAddress(100)),),
        SectorAddress(100),
    )
    source = FragmentPcm(layout)
    faults = [
        ReadFault(
            call=10 + index,
            kind=FaultKind.SHIFT,
            shift_frames=(10 + 12 * index) * 588,
        )
        for index in range(7)
    ]
    if late_c2:
        faults.append(
            ReadFault(
                call=17,
                kind=FaultKind.C2_ERROR,
                c2_masks=tuple((frame, 15) for frame in range(2352)),
            )
        )
    drive = VirtualDrive(layout, source, faults=tuple(faults))
    cancel = CancellationToken()
    with drive.open(layout.media_id, cancel=cancel) as session:
        blocks = [
            session.read(
                SectorAddress(0),
                SectorCount(5 if index < 3 else 1),
                cancel,
                bypass_cache=True,
                c2=True,
            )
            for index in range(9)
        ]
        blocks.extend(
            session.read(
                SectorAddress(0), SectorCount(10), cancel, bypass_cache=True, c2=True
            )
            for _ in range(7)
        )
        blocks.append(
            session.read(
                SectorAddress(1), SectorCount(4), cancel, bypass_cache=True, c2=True
            )
        )

    assert all(block.fresh for block in blocks)
    assert len({block.acquisition_id for block in blocks}) == 17
    original_bytes = tuple((block.pcm, block.c2_masks) for block in blocks)
    preceding = SampleRange(SampleFramePosition(0), SampleFramePosition(588))
    aligned = [
        candidate
        for block in blocks[:9]
        if (candidate := align_read(block, preceding, None, 588, cancel)) is not None
    ]
    previous = check_recovery(blocks[:9], aligned, preceding, None, cancel)
    assert previous.agreement.pcm is not None
    anchor = Anchor(preceding.start, previous.agreement.pcm)
    wanted = SampleRange(SampleFramePosition(588), SampleFramePosition(2940))
    aligned = [
        candidate
        for block in blocks
        if (candidate := align_read(block, wanted, anchor, 588, cancel)) is not None
    ]
    result = check_recovery(
        blocks, aligned, wanted, anchor, cancel, inherited_reads=len(blocks)
    )

    assert tuple((block.pcm, block.c2_masks) for block in blocks) == original_bytes
    assert not result.anchor_conflict
    for part in result.agreement.confirmed:
        start = wanted.start + part.start
        assert part.pcm == source.truth[start * 4 : (start + part.frames) * 4]
    if late_c2:
        assert result.agreement.pcm is None
        assert sum(part.frames for part in result.agreement.confirmed) == 212
    else:
        assert result.agreement.pcm == source.truth[wanted.start * 4 :]
        assert not result.agreement.unresolved

    by_id = {block.acquisition_id: block for block in blocks}
    represented = set()
    late_frames = set()
    for span in result.sources:
        assert len({item.acquisition_id for item in span.observations}) >= 6
        expected = source.truth[span.source.start * 4 : span.source.end * 4]
        for item in span.observations:
            block = by_id[item.acquisition_id]
            assert (
                block.pcm[
                    item.word_offset * 2 : item.word_offset * 2 + span.source.frames * 4
                ]
                == expected
            )
            assert block.c2_masks is not None
            assert not any(
                block.c2_masks[
                    item.word_offset // 2 : item.word_offset // 2 + span.source.frames
                ]
            )
            if item.acquisition_id == 17:
                late_frames.update(range(span.source.start, span.source.end))
        represented.update(range(span.source.start, span.source.end))
    if not late_c2:
        assert represented == set(range(wanted.start, wanted.end))
        assert late_frames == represented
    else:
        assert not late_frames
