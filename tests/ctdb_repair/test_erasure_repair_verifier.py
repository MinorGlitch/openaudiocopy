"""Independent offset-search check for hinted CTDB repair."""

import pytest
from fixtures.ctdb.repair.helpers import (
    DISC,
    ORIGINAL,
    recovery,
)

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.samples import PcmBlock
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
)
from openaudiocopy.core.repair.ctdb.analysis import analyze, plan_at_offset
from openaudiocopy.core.repair.ctdb.patch import AudioPatch
from openaudiocopy.core.verification.ctdb.accumulator import CTDBAccumulator
from openaudiocopy.external.http import Request, Response


class OfflineTransport:
    def send(self, request: Request, cancel: CancellationToken) -> Response:
        pytest.fail(f"Offline repair attempted a network request: {request.url}")


@pytest.mark.parametrize("offset", [-113, 113])
def test_offset_search_can_use_other_lanes_when_lane_zero_is_at_capacity(
    offset: int,
) -> None:
    if offset > 0:
        clean = bytes(offset * 4) + ORIGINAL[: -offset * 4]
    else:
        clean = ORIGINAL[-offset * 4 :] + bytes(-offset * 4)
    damaged = bytearray(clean)
    positions = tuple(5880 + index * 5880 + offset for index in range(9))
    for frame in positions:
        damaged[frame * 4] ^= 0x55
    audio = CTDBAccumulator(DISC)
    audio.update(0, bytes(damaged), observed=True)
    hints = tuple(
        SampleRange(SampleFramePosition(frame), SampleFramePosition(frame + 1))
        for frame in positions[:2]
    )
    token = CancellationToken()
    with pytest.raises(ValueError):
        plan_at_offset(audio, recovery(), offset, token)
    plan = analyze(audio, recovery(), token, erasures=hints)
    assert plan.offset_frames == offset
    assert len(plan.corrections) == 9
    block = PcmBlock(SampleFramePosition(0), bytes(damaged), True)
    assert AudioPatch(plan).apply(block).pcm == clean
