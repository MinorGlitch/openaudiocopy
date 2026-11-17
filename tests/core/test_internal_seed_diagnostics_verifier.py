"""A covered independent seed can still reveal contradictory read ordering."""

import random
from array import array

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.extraction.secure import bridges
from openaudiocopy.core.extraction.secure.fragments import (
    UNKNOWN,
    PairMapping,
    WordRead,
)


@pytest.mark.parametrize("cancel_second", [False, True])
def test_later_covered_seed_is_checked_without_mutating_original_maps(
    monkeypatch: pytest.MonkeyPatch, cancel_second: bool
) -> None:
    words = 160
    pcm = random.Random(179194).randbytes(words * 2)
    bridge = WordRead(1, 0, 0, pcm, bytes(words))
    target = WordRead(2, 0, 0, pcm, bytes(words))
    bridge_map = PairMapping(array("i", range(words)), {}, 0)
    positions = array("i", range(words))
    positions[32:128] = array("i", [UNKNOWN]) * 96
    pair = PairMapping(positions, {}, 0)
    frozen = array("i", positions)
    cancel = CancellationToken()
    calls = []

    def mapping(
        reference: WordRead,
        observed: WordRead,
        a: int,
        b: int,
        token: CancellationToken,
    ) -> PairMapping:
        assert reference is bridge and observed is target
        assert a == b
        calls.append(a)
        if len(calls) == 2 and cancel_second:
            token.cancel()
            token.check()
        return PairMapping(
            array("i", range(words)),
            {},
            0,
            ordering_conflicts=((64, 96),) if len(calls) == 2 else (),
        )

    monkeypatch.setattr(bridges, "map_from_fragment", mapping)
    if cancel_second:
        with pytest.raises(JobCancelled):
            bridges._extend_pair(
                bridge,
                target,
                bridge_map,
                pair,
                pair,
                0,
                0,
                cancel,
                ordered_prefix=words,
            )
    else:
        result = bridges._extend_pair(
            bridge,
            target,
            bridge_map,
            pair,
            pair,
            0,
            0,
            cancel,
            ordered_prefix=words,
        )
        assert result.positions == array("i", range(words))
        assert result.ordering_conflicts == ((64, 96),)

    assert calls == [32, 96]
    assert pair.positions == frozen
    assert pair.ordering_conflicts == ()
    assert bridge_map.positions == array("i", range(words))
