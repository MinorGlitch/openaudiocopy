"""Broad ordering uncertainty must not displace useful positioned-value hints."""

from dataclasses import replace

import pytest
from fixtures.ctdb.repair.helpers import DISC, ORIGINAL, recovery

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.samples import PcmBlock
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.repair.ctdb.analysis import analyze, plan_at_offset
from openaudiocopy.core.repair.ctdb.patch import AudioPatch
from openaudiocopy.core.verification.ctdb.accumulator import CTDBAccumulator


def _range(first: int, last: int) -> SampleRange:
    return SampleRange(SampleFramePosition(first), SampleFramePosition(last))


def prepared(
    offset: int = 0,
) -> tuple[
    CTDBAccumulator, bytes, bytes, tuple[SampleRange, ...], tuple[SampleRange, ...]
]:
    if offset > 0:
        clean = bytes(offset * 4) + ORIGINAL[: -offset * 4]
    elif offset < 0:
        clean = ORIGINAL[-offset * 4 :] + bytes(-offset * 4)
    else:
        clean = ORIGINAL
    positions = tuple(3 * 5880 + 23 + index * 5880 + offset for index in range(9))
    damaged = bytearray(clean)
    for frame in positions:
        damaged[frame * 4] ^= 0x55
    audio = CTDBAccumulator(DISC)
    audio.update(0, bytes(damaged), observed=True)
    precise = tuple(_range(frame, frame + 1) for frame in positions[:2])
    broad = (_range(5880 + offset, 3 * 5880 + offset),)
    return audio, clean, bytes(damaged), precise, broad


@pytest.mark.parametrize("offset", [-113, 0, 113])
def test_precise_hints_survive_false_order_erasures_and_offset_search(
    offset: int,
) -> None:
    audio, clean, damaged, precise, broad = prepared(offset)
    token = CancellationToken()
    with pytest.raises(ValueError):
        plan_at_offset(audio, recovery(), offset, token)
    # Two known errors allow all nine to be repaired. The broad clean interval
    # adds two false erasures, exhausting capacity if both sets are merged first.
    with pytest.raises(ValueError):
        plan_at_offset(audio, recovery(), offset, token, erasures=(*precise, *broad))

    plan = analyze(audio, recovery(), token, erasures=precise, uncertain=broad)
    assert plan.offset_frames == offset
    assert len(plan.corrections) == 9
    assert (
        AudioPatch(plan).apply(PcmBlock(SampleFramePosition(0), damaged, True)).pcm
        == clean
    )

    bad_crc = replace(
        recovery(), entry=replace(recovery().entry, crc32=recovery().entry.crc32 ^ 1)
    )
    with pytest.raises(ValueError):
        plan_at_offset(audio, bad_crc, offset, token, erasures=precise, uncertain=broad)


@pytest.mark.parametrize("offset", [-113, 113])
def test_offset_discovery_can_require_the_complete_broader_hint_set(
    offset: int,
) -> None:
    audio, clean, damaged, precise, _ = prepared(offset)
    # No precise value history exists. The ordering-derived bounds happen to
    # identify useful erasures, and remain eligible as the third complete set.
    plan = analyze(audio, recovery(), CancellationToken(), uncertain=precise)
    assert plan.offset_frames == offset
    assert len(plan.corrections) == 9
    assert (
        AudioPatch(plan).apply(PcmBlock(SampleFramePosition(0), damaged, True)).pcm
        == clean
    )
