"""Known suspect positions supplement parity without becoming trusted PCM values."""

import random

import pytest
from openaudiocopy_kernels import decode

from openaudiocopy.core.verification.ctdb.field import multiply, power


def _syndrome(
    errors: tuple[tuple[int, int], ...], blocks: int, count: int
) -> tuple[int, ...]:
    # This portable bitwise field arithmetic is separate from the decoder's
    # logarithm tables and native error-locator implementation.
    result = []
    for index in range(count):
        value = 0
        for block, magnitude in errors:
            value ^= multiply(magnitude, power((blocks - 1 - block) * index))
        result.append(value)
    return tuple(result)


@pytest.mark.parametrize("symbols", [4, 8, 16])
@pytest.mark.parametrize("blocks", [29, 36000])
def test_mixed_unknown_errors_and_false_erasure_hints_at_capacity(
    symbols: int,
    blocks: int,
) -> None:
    rng = random.Random(1703 + symbols + blocks)
    for known_count in range(symbols + 1):
        unknown_count = (symbols - known_count) // 2
        positions = rng.sample(range(blocks), known_count + unknown_count)
        for false_hint in (False, True):
            errors = tuple(
                sorted(
                    (position, rng.randrange(1, 65536))
                    for index, position in enumerate(positions)
                    if not (false_hint and index < known_count and index % 2 == 0)
                )
            )
            difference = _syndrome(errors, blocks, symbols)
            assert (
                decode(difference, blocks, erasures=tuple(positions[:known_count]))
                == errors
            )


def test_known_locations_recover_damage_beyond_unknown_error_capacity() -> None:
    errors = tuple((block, 177 + block) for block in range(9))
    difference = _syndrome(errors, 32, 16)
    with pytest.raises(ValueError):
        decode(difference, 32)
    assert decode(difference, 32, erasures=(0, 1)) == errors


def test_full_erasure_budget_cannot_establish_an_unknown_offset() -> None:
    errors = ((3, 15), (7, 39), (13, 65), (19, 82))
    difference = _syndrome(errors, 32, 4)
    assert decode(difference, 32, erasures=(3, 7, 13, 19)) == errors
    with pytest.raises(ValueError, match="parity"):
        decode(difference, 32, erasures=(3, 7, 13, 19), search_offset=True)


@pytest.mark.parametrize("erasures", [(-1,), (32,), (3, 3), (True,), tuple(range(17))])
def test_invalid_erasure_hints_are_rejected_even_with_zero_syndromes(
    erasures: tuple[int, ...],
) -> None:
    with pytest.raises(ValueError, match="erasure"):
        decode((0,) * 16, 32, erasures=erasures)


def test_wrong_erasure_hints_do_not_override_unsatisfied_equations() -> None:
    errors = tuple((block, 1001 + block) for block in range(9))
    difference = _syndrome(errors, 32, 16)
    with pytest.raises(ValueError):
        decode(difference, 32, erasures=(25, 26))


@pytest.mark.parametrize(
    ("offset", "program_start"),
    [
        # The largest offsets reach the recovery window's edges, where the
        # program start changes which absolute frames the hints name.
        (-5879, 0),
        (-5879, 150 * 588),
        (5879, 0),
        (5879, 150 * 588),
        (-17, 0),
        (0, 150 * 588),
        (29, 0),
    ],
)
def test_frame_hints_repair_more_than_eight_errors_without_moving_audio(
    offset: int,
    program_start: int,
) -> None:
    from dataclasses import replace

    from support.ctdb_repair import DISC, ORIGINAL, recovery

    from openaudiocopy.core.control import CancellationToken
    from openaudiocopy.core.extraction.samples import PcmBlock
    from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
    from openaudiocopy.core.repair.ctdb.analysis import analyze, plan_at_offset
    from openaudiocopy.core.repair.ctdb.patch import AudioPatch
    from openaudiocopy.core.verification.ctdb.accumulator import CTDBAccumulator

    if offset > 0:
        clean = bytes(offset * 4) + ORIGINAL[: -offset * 4]
    elif offset < 0:
        clean = ORIGINAL[-offset * 4 :] + bytes(-offset * 4)
    else:
        clean = ORIGINAL
    damaged = bytearray(clean)
    positions = [5880 + 23 + block * 5880 + offset for block in range(9)]
    for frame in positions:
        damaged[frame * 4] ^= 0x55
    audio = CTDBAccumulator(replace(DISC, start_sector=program_start // 588))
    audio.update(program_start, bytes(damaged), observed=True)
    hints = tuple(
        SampleRange(
            SampleFramePosition(frame + program_start),
            SampleFramePosition(frame + program_start + 1),
        )
        for frame in positions[:2]
    )
    with pytest.raises(ValueError):
        plan_at_offset(audio, recovery(), offset, CancellationToken())
    plan = analyze(audio, recovery(), CancellationToken(), erasures=hints)
    assert plan.offset_frames == offset
    assert len(plan.corrections) == 9
    block = PcmBlock(SampleFramePosition(program_start), bytes(damaged), True)
    assert AudioPatch(plan).apply(block).pcm == clean
    wrong = recovery()
    wrong = replace(wrong, entry=replace(wrong.entry, crc32=wrong.entry.crc32 ^ 1))
    with pytest.raises(ValueError, match="CRC"):
        plan_at_offset(audio, wrong, offset, CancellationToken(), erasures=hints)


def test_range_mapping_is_bounded_and_matches_explicit_word_positions() -> None:
    from openaudiocopy_kernels import hint_positions

    from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
    from openaudiocopy.core.repair.ctdb.erasures import ErasureHints
    from openaudiocopy.core.repair.ctdb.records import LANES

    ranges = tuple(
        SampleRange(SampleFramePosition(start), SampleFramePosition(end))
        for start, end in ((6000, 6500), (5000, 6200), (16001, 16009), (20000, 35000))
    )
    hints = ErasureHints(ranges)
    for origin in (-11757, 0, 1999, 11760):
        for lane in (0, 1, 99, LANES - 1):
            expected = tuple(
                block
                for block in range(10)
                if any(
                    span.start * 2 <= origin + lane + block * LANES < span.end * 2
                    for span in ranges
                )
            )
            positions = hint_positions(hints.intervals, origin, lane, LANES, 10, 16)
            assert positions == expected
    huge = ErasureHints(
        (SampleRange(SampleFramePosition(0), SampleFramePosition(100000000)),)
    )
    assert hint_positions(huge.intervals, 0, 0, LANES, 36000, 16) == ()


def test_false_hints_cannot_displace_a_complete_crc_valid_repair() -> None:
    from dataclasses import replace

    from support.ctdb_repair import DISC, ORIGINAL, recovery

    from openaudiocopy.core.control import CancellationToken
    from openaudiocopy.core.extraction.samples import PcmBlock
    from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
    from openaudiocopy.core.repair.ctdb.analysis import plan_at_offset
    from openaudiocopy.core.repair.ctdb.patch import AudioPatch
    from openaudiocopy.core.verification.ctdb.accumulator import CTDBAccumulator

    record = recovery()
    record = replace(
        record,
        planes=record.planes[:4],
        entry=replace(record.entry, syndrome=record.entry.syndrome[:4]),
    )
    frame = 5880 + 8 * 5880 + 23
    damaged = bytearray(ORIGINAL)
    damaged[frame * 4] ^= 7
    audio = CTDBAccumulator(DISC)
    audio.update(0, bytes(damaged), observed=True)
    hints = tuple(
        SampleRange(
            SampleFramePosition(5880 + block * 5880 + 23),
            SampleFramePosition(5880 + block * 5880 + 24),
        )
        for block in range(4)
    )
    difference = tuple(
        left ^ right
        for left, right in zip(audio.column(0, 46)[:4], record.column(46), strict=True)
    )
    # Four false positions can satisfy four equations with the wrong changes.
    # The ordinary repair has one correct change and already satisfies the CRC.
    alternative = decode(difference, 12, erasures=(0, 1, 2, 3))
    assert tuple(block for block, _ in alternative) == (0, 1, 2, 3)
    plan = plan_at_offset(audio, record, 0, CancellationToken(), erasures=hints)
    assert len(plan.corrections) == 1
    assert plan.corrections[0].word == frame * 2
    block = PcmBlock(SampleFramePosition(0), bytes(damaged), True)
    assert AudioPatch(plan).apply(block).pcm == ORIGINAL
