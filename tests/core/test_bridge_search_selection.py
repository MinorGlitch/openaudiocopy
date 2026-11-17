"""Useful bridge searches survive extra packet tails and overlapping coverage."""

import random
from array import array
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.secure import bridges
from openaudiocopy.core.extraction.secure.fragments import (
    UNKNOWN,
    PairMapping,
    WordRead,
    map_read,
)
from openaudiocopy.core.extraction.secure.positions import word_positions


def _read(identifier: int, words: int = 512) -> WordRead:
    pcm = random.Random(93131).randbytes(words * 2)
    return WordRead(identifier, 0, 0, pcm, bytes(words))


def _partial(words: int, first: int, end: int) -> PairMapping:
    positions = array("i", [UNKNOWN]) * words
    positions[first:end] = word_positions(first, end)
    return PairMapping(positions, {}, 0, True)


def test_packet_tail_does_not_disqualify_a_useful_original_bridge() -> None:
    reference = _read(1, 256)
    observed = replace(reference, acquisition_id=2, pcm=reference.pcm + b"\x71" * 88)
    observed = replace(observed, flags=bytes(observed.words))

    mapping = map_read(reference, observed, CancellationToken())

    assert mapping.insertions == {256: (256, 44)}
    assert bridges._offset(mapping, CancellationToken()) == 0
    composed = bridges._compose(
        PairMapping(word_positions(0, reference.words), {}, 0),
        mapping,
        CancellationToken(),
    )
    assert composed.positions == word_positions(0, 256)
    assert composed.insertions == {}


@pytest.mark.parametrize("boundary", [0, 128, 255, 257])
def test_internal_or_out_of_bounds_insertions_cannot_be_composed(boundary: int) -> None:
    mapping = PairMapping(word_positions(0, 256), {boundary: (boundary, 4)}, 0)

    assert bridges._offset(mapping, CancellationToken()) is None


@pytest.mark.parametrize("position,count", [(255, 4), (257, 4), (256, 0)])
def test_packet_tail_must_continue_the_established_positions(
    position: int, count: int
) -> None:
    mapping = PairMapping(word_positions(0, 256), {256: (position, count)}, 0)

    assert bridges._offset(mapping, CancellationToken()) is None


def test_bridge_budget_prioritizes_remaining_unknown_positions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reference = _read(1)
    target = replace(reference, acquisition_id=99)
    reads = [reference]
    maps = [PairMapping(word_positions(0, reference.words), {}, 0)]
    for index in range(5):
        # Each path shares the same useful first half but has different audio
        # elsewhere, so none is an identical-packet duplicate.
        pcm = bytearray(reference.pcm)
        pcm[768:770] = b"\0\0"
        pcm[800:802] = index.to_bytes(2, "little")
        reads.append(replace(reference, acquisition_id=index + 2, pcm=bytes(pcm)))
        maps.append(_partial(reference.words, 0, 256))
    reads.append(replace(reference, acquisition_id=10))
    maps.append(_partial(reference.words, 256, reference.words))
    reads.append(target)
    target_positions = word_positions(0, reference.words)
    target_positions[128:384] = array("i", [UNKNOWN]) * 256
    maps.append(PairMapping(target_positions, {}, 0, True))
    originals = [array("i", mapping.positions) for mapping in maps]

    original_map = bridges.map_read
    searched: list[int] = []

    def record(
        reference: WordRead, observed: WordRead, cancel: CancellationToken
    ) -> PairMapping:
        if observed.acquisition_id == target.acquisition_id:
            searched.append(reference.acquisition_id)
        return original_map(reference, observed, cancel)

    monkeypatch.setattr(bridges, "map_read", record)
    result = bridges.prepare_bridges(tuple(reads), maps, CancellationToken())

    assert result.maps[-1].positions == word_positions(0, reference.words)
    assert set(searched[:2]) == {2, 10}
    assert len(searched) == bridges.MAX_BRIDGES
    assert all(
        mapping.positions == before
        for mapping, before in zip(maps, originals, strict=True)
    )


def test_raw_matching_run_supplies_only_frozen_known_bridge_coordinates() -> None:
    reference = _read(1, 256)
    bridge = replace(reference, acquisition_id=2)
    target = replace(reference, acquisition_id=3)
    bridge_positions = word_positions(0, 256)
    bridge_positions[96:178] = array("i", [UNKNOWN]) * 82
    bridge_positions[192:] = array("i", [UNKNOWN]) * 64
    target_positions = word_positions(0, 256)
    target_positions[96:192] = array("i", [UNKNOWN]) * 96
    maps = [
        PairMapping(word_positions(0, 256), {}, 0),
        PairMapping(bridge_positions, {}, 0, True),
        PairMapping(target_positions, {}, 0, True),
    ]
    originals = [array("i", mapping.positions) for mapping in maps]

    prepared = bridges.prepare_bridges(
        (reference, bridge, target), maps, CancellationToken()
    )

    # The unchanged pair mapper can compare the entire raw matching run. The
    # bridge's unknown interior supplies no coordinates, even after that search.
    placed = prepared.maps[2].positions
    assert placed[96:178] == array("i", [UNKNOWN]) * 82
    assert placed[178:192] == word_positions(178, 192)
    assert all(
        mapping.positions == before
        for mapping, before in zip(maps, originals, strict=True)
    )

    # Internal starts still require an entirely placed 32-word anchor. The
    # shorter known tail that scheduled this ordinary pair search cannot seed one.
    assert not bridges._inner_fragments(
        bridge, target, maps[1], maps[2], 0, 0, CancellationToken()
    )
