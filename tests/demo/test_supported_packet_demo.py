"""Ordinary virtual captures exercise supported whole-packet placement."""

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.secure.alignment import Anchor, align_read
from openaudiocopy.core.extraction.secure.checks import check_recovery
from openaudiocopy.core.models.units import SampleFrameCount, SampleFramePosition
from openaudiocopy.demo.audio import AlbumPcm
from openaudiocopy.demo.packet_placement import supported_packet_scenario


def test_actual_virtual_captures_recover_both_uncontested_support_levels() -> None:
    scenario = supported_packet_scenario()
    token = CancellationToken()
    with scenario.drive.open(scenario.drive.layout.media_id, cancel=token) as session:
        blocks = [
            session.read(
                scenario.command_start,
                scenario.command_count,
                token,
                bypass_cache=True,
                c2=True,
            )
            for _ in range(16)
        ]
    assert len({block.acquisition_id for block in blocks}) == 16
    assert all(block.fresh for block in blocks)
    before = tuple(blocks)

    candidates = [
        candidate
        for block in blocks
        if (candidate := align_read(block, scenario.preceding, None, 588, token))
        is not None
    ]
    preceding = check_recovery(blocks, candidates, scenario.preceding, None, token)
    assert preceding.agreement.pcm is not None
    anchor = Anchor(scenario.preceding.start, preceding.agreement.pcm)
    candidates = [
        candidate
        for block in blocks
        if (candidate := align_read(block, scenario.wanted, anchor, 588, token))
        is not None
    ]
    result = check_recovery(
        blocks,
        candidates,
        scenario.wanted,
        anchor,
        token,
        inherited_reads=len(blocks),
    )

    # Expected pristine PCM is read only after ordinary original-based selection.
    expected = AlbumPcm(scenario.drive.layout).read(
        scenario.wanted.start, SampleFrameCount(588)
    )
    assert tuple(blocks) == before
    assert result.agreement.pcm == expected
    assert len(result.agreement.confirmed) == 1
    part = result.agreement.confirmed[0]
    assert part.start == 0
    assert part.pcm == expected
    assert not result.agreement.unresolved
    assert not result.anchor_conflict
    by_id = {block.acquisition_id: block for block in blocks}
    represented = set()
    for span in result.sources:
        supporters = {item.acquisition_id for item in span.observations}
        if span.source.start < scenario.wanted.start + 294:
            assert span.source.end <= scenario.wanted.start + 294
            assert supporters == {1, 2, 3, 4, 5, 10, 11, 12, 13, 14, 15, 16}
        else:
            assert supporters == {1, 2, 3, 4, 5}
        for item in span.observations:
            block = by_id[item.acquisition_id]
            observed = block.pcm[
                item.word_offset * 2 : item.word_offset * 2 + span.source.frames * 4
            ]
            assert observed == AlbumPcm(scenario.drive.layout).read(
                SampleFramePosition(span.source.start),
                SampleFrameCount(span.source.frames),
            )
        represented.update(range(span.source.start, span.source.end))
    assert represented == set(range(scenario.wanted.start, scenario.wanted.end))
