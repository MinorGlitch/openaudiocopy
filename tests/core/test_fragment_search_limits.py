"""Long substitution runs must not consume the budget for actual sample slips."""

import random
import struct
from array import array

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.secure.fragments import (
    DELETED,
    MAX_DISCONTINUITIES,
    UNKNOWN,
    WordRead,
    map_read,
)
from openaudiocopy.core.extraction.secure.positions import MAX_PACKET_WORDS
from openaudiocopy.core.extraction.secure.reconstruction import reconstruct
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
)


def _words(count: int) -> list[int]:
    rng = random.Random(901173)
    return [rng.randrange(65536) for _ in range(count)]


def _pcm(words: list[int]) -> bytes:
    return struct.pack(f"<{len(words)}H", *words)


def _read(words: list[int], flags: bytes | None = None) -> WordRead:
    return WordRead(
        acquisition_id=1,
        read_start=0,
        word_offset=0,
        pcm=_pcm(words),
        flags=flags if flags is not None else bytes(len(words)),
    )


def _substitutions(words: list[int]) -> list[int]:
    observed = words.copy()
    for index in range(100, 1400, 96):
        observed[index] ^= 0xA55A
    return observed


def test_largest_packet_retains_positions_after_many_substitutions() -> None:
    reference = _words(MAX_PACKET_WORDS)
    observed = reference.copy()
    for index in range(32, len(observed) - 32, 33):
        observed[index] ^= 0xA55A

    mapped = map_read(_read(reference), _read(observed), CancellationToken())

    assert not mapped.ambiguous
    assert mapped.discontinuities == 0
    assert mapped.positions == array("i", range(len(reference)))
    assert not mapped.insertions


def test_packet_size_limit_still_rejects_oversized_inputs() -> None:
    read = _read(_words(MAX_PACKET_WORDS + 1))

    with pytest.raises(ValueError, match="packet bound"):
        map_read(read, read, CancellationToken())


@pytest.mark.parametrize("slips", [1, MAX_DISCONTINUITIES])
def test_many_substitutions_leave_the_full_slip_budget_available(slips: int) -> None:
    reference = _words(5000)
    observed = _substitutions(reference)
    removed = [2000 + index * 200 for index in range(slips)]
    for index in reversed(removed):
        del observed[index]

    mapped = map_read(_read(reference), _read(observed), CancellationToken())
    expected = [
        DELETED if index in removed else index - sum(point < index for point in removed)
        for index in range(len(reference))
    ]

    assert not mapped.ambiguous
    assert mapped.discontinuities == slips
    assert mapped.positions == array("i", expected)


def test_ninth_slip_remains_unplaced_after_many_substitutions() -> None:
    reference = _words(5000)
    observed = _substitutions(reference)
    removed = [2000 + index * 200 for index in range(MAX_DISCONTINUITIES + 1)]
    for index in reversed(removed):
        del observed[index]

    mapped = map_read(_read(reference), _read(observed), CancellationToken())

    assert mapped.ambiguous
    assert mapped.discontinuities == MAX_DISCONTINUITIES
    assert all(position == UNKNOWN for position in mapped.positions[removed[-1] :])
    assert mapped.positions[removed[-1] - 1] == removed[-1] - 1 - MAX_DISCONTINUITIES


def test_repetition_still_rejects_competing_shifts_after_many_substitutions() -> None:
    reference = _words(2000) + [101, 202] * 300 + _words(200)
    observed = _substitutions(reference)
    observed[2100] ^= 0xA55A

    mapped = map_read(_read(reference), _read(observed), CancellationToken())

    assert mapped.ambiguous
    assert mapped.positions[2099] == 2099
    assert all(position == UNKNOWN for position in mapped.positions[2100:])


def test_flagged_anchor_does_not_resolve_later_damage() -> None:
    reference = _words(3000)
    observed = _substitutions(reference)
    observed[2000] ^= 0xA55A
    flags = bytes(2000) + bytes([1]) * 1000

    mapped = map_read(_read(reference), _read(observed, flags), CancellationToken())

    assert mapped.ambiguous
    assert mapped.positions[1999] == 1999
    assert all(position == UNKNOWN for position in mapped.positions[2000:])


class _CancelDuringMapping(CancellationToken):
    def __init__(self) -> None:
        super().__init__()
        self.checks = 0

    def check(self) -> None:
        self.checks += 1
        if self.checks == 2000:
            self.cancel()
        super().check()


def test_cancellation_interrupts_extended_substitution_mapping() -> None:
    reference = _words(MAX_PACKET_WORDS)
    observed = reference.copy()
    for index in range(32, len(observed) - 32, 33):
        observed[index] ^= 0xA55A
    cancel = _CancelDuringMapping()

    with pytest.raises(JobCancelled):
        map_read(_read(reference), _read(observed), cancel)

    assert cancel.checks == 2000


@pytest.mark.parametrize("reverse", [False, True])
def test_late_conflicting_slips_are_not_hidden_by_earlier_substitutions(
    reverse: bool,
) -> None:
    original = _words(4704)
    blocks = []
    for index in range(16):
        observed = original.copy()
        for position in range(100 + index % 4 * 3, 1400, 96):
            observed[position] ^= 0xA55A
        if index < 8:
            del observed[2000]
        else:
            observed.insert(2000, original[2000])
        blocks.append(
            ReadBlock(
                media_id="late-conflicting-slips",
                start=SectorAddress(0),
                pcm=_pcm(observed[:3528]),
                acquisition_id=index + 1,
                fresh=True,
            )
        )
    if reverse:
        blocks.reverse()

    result = reconstruct(
        blocks,
        SampleRange(SampleFramePosition(0), SampleFramePosition(1176)),
        None,
        6,
        CancellationToken(),
    )

    assert result.ordering_required
    assert result.agreement.pcm is None
    assert result.agreement.unresolved
