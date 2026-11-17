"""One clean packet occurrence cannot locate two repeated reference passages."""

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.secure.alignment import Anchor, align_read
from openaudiocopy.core.extraction.secure.checks import check_recovery
from openaudiocopy.core.models.units import SampleFrameCount
from openaudiocopy.demo.packet_placement import (
    RepeatedPassagePcm,
    repeated_packet_scenario,
)


@pytest.mark.parametrize(
    ("packet_passage_start", "reference_gap"),
    [(700, 300), (2500, 300), (1250, 1100)],
)
def test_virtual_repeated_passage_does_not_outvote_correct_middle(
    packet_passage_start: int,
    reference_gap: int,
) -> None:
    scenario = repeated_packet_scenario(
        packet_passage_start=packet_passage_start, reference_gap=reference_gap
    )
    token = CancellationToken()
    with scenario.drive.open(scenario.drive.layout.media_id, cancel=token) as session:
        blocks = [
            session.read(
                scenario.command_start,
                scenario.command_count,
                token,
                c2=True,
                bypass_cache=True,
            )
            for _ in range(16)
        ]
    assert len({block.acquisition_id for block in blocks}) == 16
    before = tuple(blocks)
    candidates = [
        candidate
        for block in blocks
        if (candidate := align_read(block, scenario.preceding, None, 588, token))
        is not None
    ]
    earlier = check_recovery(blocks, candidates, scenario.preceding, None, token)
    assert earlier.agreement.pcm is not None
    anchor = Anchor(scenario.preceding.start, earlier.agreement.pcm)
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

    expected = RepeatedPassagePcm(
        scenario.drive.layout, packet_passage_start, reference_gap
    ).read(scenario.wanted.start, SampleFrameCount(scenario.wanted.frames))
    selected = {
        part.start + index: part.pcm[index * 4 : (index + 1) * 4]
        for part in result.agreement.confirmed
        for index in range(part.frames)
    }
    assert tuple(blocks) == before
    assert selected
    assert all(
        value == expected[index * 4 : (index + 1) * 4]
        for index, value in selected.items()
    )
    for first in (820, 820 + reference_gap):
        assert all(
            frame - scenario.wanted.start not in selected
            for frame in range(first, first + 8)
        )
    assert all(
        item.acquisition_id < 10
        for span in result.sources
        for item in span.observations
    )
