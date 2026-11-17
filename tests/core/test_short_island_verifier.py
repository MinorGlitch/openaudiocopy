"""Independent checks of sparse matching around real ordering changes."""

import random
import struct
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.extraction.secure import fragments
from openaudiocopy.core.extraction.secure.fragments import (
    DELETED,
    UNKNOWN,
    WordRead,
    _matching_pieces,
    map_read,
)


def _read(values: list[int], identity: int) -> WordRead:
    return WordRead(
        acquisition_id=identity,
        read_start=0,
        word_offset=0,
        pcm=struct.pack(f"<{len(values)}H", *values),
        flags=bytes(len(values)),
    )


@pytest.mark.parametrize("seed", [18291, 33017])
@pytest.mark.parametrize("width", [1, 2, 7])
@pytest.mark.parametrize("fault", ["omission", "insertion"])
def test_bulk_sparse_matches_preserve_a_later_real_ordering_change(
    seed: int,
    width: int,
    fault: str,
) -> None:
    values = random.Random(seed).sample(range(1, 30000), 1200)
    changed = values.copy()
    for position in range(100, 200, 2):
        changed[position] += 32768
    if fault == "omission":
        del changed[250 : 250 + width]
    else:
        changed[250:250] = list(range(62000, 62000 + width))
    reference, observed = _read(values, 1), _read(changed, 2)
    originals = reference, observed

    mapping = map_read(reference, observed, CancellationToken())

    for position in range(132, 180):
        assert mapping.positions[position] == (
            UNKNOWN if position % 2 == 0 else position
        )
    assert mapping.discontinuities == 1
    if fault == "omission":
        assert list(mapping.positions[250 : 250 + width]) == [DELETED] * width
        assert not mapping.insertions
        assert list(mapping.positions[250 + width :]) == list(range(250, len(changed)))
    else:
        assert mapping.insertions == {250: (250, width)}
        assert list(mapping.positions[250:]) == list(range(250 + width, len(changed)))
    assert (reference, observed) == originals


def test_bulk_matching_does_not_cross_an_unequal_replacement() -> None:
    values = random.Random(6219).sample(range(1, 30000), 1200)
    changed = values.copy()
    for position in range(100, 300, 2):
        changed[position] += 32768
    changed[350:360] = list(range(62000, 62015))

    mapping = map_read(_read(values, 1), _read(changed, 2), CancellationToken())

    assert mapping.positions[299] == 299
    assert all(position == UNKNOWN for position in mapping.positions[350:])
    assert mapping.ambiguous


@pytest.mark.parametrize("pattern", ["silence", "repetition", "swapped_channels"])
def test_repeated_or_swapped_words_cannot_supply_unique_sparse_alignment(
    pattern: str,
) -> None:
    if pattern == "silence":
        values = [0] * 300
        changed = [0 if index % 2 else 50000 for index in range(300)]
    elif pattern == "repetition":
        values = [1, 2, 3, 4] * 75
        changed = values[1:] + values[:1]
    else:
        values = list(range(1, 301))
        changed = [
            value
            for pair in zip(values[1::2], values[::2], strict=True)
            for value in pair
        ]

    assert not _matching_pieces(
        _read(values, 1), _read(changed, 2), 0, 0, CancellationToken()
    )


@pytest.mark.parametrize("marked_read", ["reference", "observed"])
def test_marked_single_word_islands_cannot_complete_clean_coverage(
    marked_read: str,
) -> None:
    values = list(range(1, 301))
    changed = [value + 32768 for value in values]
    for position in range(1, 66, 2):
        changed[position] = values[position]
    reference, observed = _read(values, 1), _read(changed, 2)
    flags = bytearray(300)
    flags[1] = flags[3] = 1
    if marked_read == "reference":
        reference = replace(reference, flags=bytes(flags))
    else:
        observed = replace(observed, flags=bytes(flags))

    assert not _matching_pieces(reference, observed, 0, 0, CancellationToken())


def test_search_boundary_excludes_a_distant_word_from_alignment_evidence() -> None:
    values = list(range(1, 401))
    changed = [value + 32768 for value in values]
    for position in range(1, 62, 2):
        changed[position] = values[position]
    changed[129] = values[129]

    assert not _matching_pieces(
        _read(values, 1), _read(changed, 2), 0, 0, CancellationToken()
    )
    changed[128] = values[128]
    assert _matching_pieces(
        _read(values, 1), _read(changed, 2), 0, 0, CancellationToken()
    )


def test_equal_length_flanks_do_not_hide_a_short_compensated_slip() -> None:
    rng = random.Random(18291)
    values = rng.sample(range(1, 30000), 600)
    changed = values.copy()
    changed[100:192] = list(range(50000, 50092))
    changed[136:152] = values[140:156]

    mapping = map_read(_read(values, 1), _read(changed, 2), CancellationToken())

    # The long matching suffix has its old offset, but the interior has a
    # different established offset. Equal endpoint distances cannot place it.
    assert all(position == UNKNOWN for position in mapping.positions[100:192])


def test_cancellation_after_sparse_search_stops_bulk_mapping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    values = list(range(1, 1201))
    changed = values.copy()
    for position in range(100, 1000, 2):
        changed[position] += 32768
    cancel = CancellationToken()
    search = fragments._matching_pieces

    def cancel_after_search(
        reference: WordRead,
        observed: WordRead,
        a: int,
        b: int,
        token: CancellationToken,
    ) -> list[tuple[int, int]]:
        matches = search(reference, observed, a, b, token)
        assert matches
        cancel.cancel()
        return matches

    monkeypatch.setattr(fragments, "_matching_pieces", cancel_after_search)
    with pytest.raises(JobCancelled):
        map_read(_read(values, 1), _read(changed, 2), cancel)
