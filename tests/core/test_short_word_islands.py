"""Dense substitutions must not hide exact original-word positions."""

import random
import struct
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.secure.fragments import (
    UNKNOWN,
    WordRead,
    _matching_pieces,
    map_read,
)
from openaudiocopy.core.extraction.secure.reconstruction import reconstruct
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
)


def word_read(values: list[int], identity: int = 1) -> WordRead:
    return WordRead(
        identity, 0, 0, struct.pack(f"<{len(values)}H", *values), bytes(len(values))
    )


@pytest.mark.parametrize("seed", [391, 751, 1537])
@pytest.mark.parametrize("spacing", [2, 3, 5, 9])
def test_dense_exact_islands_keep_positions_without_filling_substitutions(
    seed: int, spacing: int
) -> None:
    rng = random.Random(seed)
    values = rng.sample(range(1, 30000), 1200)
    damaged = values.copy()
    changed = set(range(100, 1000, spacing))
    for index in changed:
        damaged[index] += 32768
    reference, observed = word_read(values), word_read(damaged, 2)

    mapping = map_read(reference, observed, CancellationToken())

    assert mapping.ambiguous
    assert not mapping.discontinuities and not mapping.insertions
    # Repeated short advances must not exhaust the unchanged packet search bound.
    for index in range(132, 960):
        assert mapping.positions[index] == (UNKNOWN if index in changed else index)
    assert mapping.positions[-1] == len(values) - 1


def test_single_word_islands_need_32_distinct_clean_positions() -> None:
    values = list(range(1, 301))
    damaged = [value + 1000 for value in values]
    for index in range(1, 64, 2):
        damaged[index] = values[index]
    reference, observed = word_read(values), word_read(damaged)
    assert _matching_pieces(reference, observed, 0, 0, CancellationToken())

    flags = bytearray(observed.flags)
    flags[1] = 1
    assert not _matching_pieces(
        reference, replace(observed, flags=bytes(flags)), 0, 0, CancellationToken()
    )
    damaged[1] = values[3]
    assert not _matching_pieces(
        reference, word_read(damaged), 0, 0, CancellationToken()
    )


def test_repeated_keys_do_not_discard_other_unique_matching_words() -> None:
    values = list(range(1, 301))
    values[3] = values[5]
    damaged = [value + 1000 for value in values]
    for index in range(1, 70, 2):
        damaged[index] = values[index]

    matches = _matching_pieces(
        word_read(values), word_read(damaged), 0, 0, CancellationToken()
    )

    # The two occurrences of one key cannot place either occurrence. The other
    # 33 independent word positions still meet the ordinary coverage floor.
    assert matches == [
        (index, index) for index in range(1, 70, 2) if index not in (3, 5)
    ]


def test_unique_displaced_key_still_vetoes_other_matching_islands() -> None:
    values = list(range(1, 301))
    values[3] = values[5]
    damaged = [value + 1000 for value in values]
    for index in range(1, 70, 2):
        damaged[index] = values[index]
    damaged[73] = values[75]

    assert not _matching_pieces(
        word_read(values), word_read(damaged), 0, 0, CancellationToken()
    )


@pytest.mark.parametrize("shift", [1, 2, 4])
def test_compensated_slip_inside_sparse_matches_cannot_be_assigned_nominal_positions(
    shift: int,
) -> None:
    rng = random.Random(16217)
    values = rng.sample(range(1, 30000), 600)
    damaged = values.copy()
    for index in range(100, 300, 2):
        damaged[index] += 32768
    damaged[140:156] = values[140 + shift : 156 + shift]

    mapping = map_read(word_read(values), word_read(damaged), CancellationToken())

    for index in range(140, 156):
        position = mapping.positions[index]
        assert position == UNKNOWN or damaged[position] == values[index]


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("wrong_reads", [7, 9])
def test_original_stereo_votes_keep_both_values_and_the_actual_majority(
    reverse: bool, wrong_reads: int
) -> None:
    rng = random.Random(7103)
    values = rng.sample(range(1, 30000), 1200)
    damaged = values.copy()
    for index in range(101, 801, 2):
        damaged[index] += 32768
    original = word_read(values).pcm
    wrong = word_read(damaged).pcm
    blocks = [
        ReadBlock(
            media_id="short-word-islands",
            start=SectorAddress(0),
            pcm=wrong if index < wrong_reads else original,
            acquisition_id=index + 1,
            fresh=True,
        )
        for index in range(16)
    ]
    if reverse:
        blocks.reverse()
    wanted = SampleRange(SampleFramePosition(0), SampleFramePosition(588))

    result = reconstruct(blocks, wanted, None, 6, CancellationToken())

    expected = wrong if wrong_reads > 8 else original
    assert result.agreement.pcm == expected[:2352]
    assert all(
        any(
            span.start <= frame < span.end
            for span in result.agreement.conflicting_ranges
        )
        for frame in range(50, 400)
    )
    by_id = {block.acquisition_id: block for block in blocks}
    for span in result.sources:
        for source in span.observations:
            offset = source.word_offset * 2
            assert (
                by_id[source.acquisition_id].pcm[
                    offset : offset + span.source.frames * 4
                ]
                == expected[span.source.start * 4 : span.source.end * 4]
            )


def test_short_word_refinement_remains_cancellable() -> None:
    class CancelLater(CancellationToken):
        calls = 0

        def check(self) -> None:
            self.calls += 1
            if self.calls == 8:
                self.cancel()
            super().check()

    values = list(range(1, 301))
    damaged = [
        value if index % 2 else value + 1000 for index, value in enumerate(values)
    ]
    with pytest.raises(JobCancelled):
        _matching_pieces(word_read(values), word_read(damaged), 0, 0, CancelLater())
