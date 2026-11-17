"""Bridge discovery must not depend on a matching run's alignment in a packet."""

import random
from array import array
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.extraction.secure.bridges import _shared_fragment_score
from openaudiocopy.core.extraction.secure.fragments import (
    UNKNOWN,
    PairMapping,
    WordRead,
)


def _pair(
    start: int, length: int
) -> tuple[WordRead, WordRead, PairMapping, PairMapping]:
    rng = random.Random(230511)
    words = array("H", (rng.randrange(65536) for _ in range(256)))
    # Different values outside the authored shared fragment cannot form anchors.
    changed = array("H", (value ^ 0x5B19 for value in words))
    changed[start : start + length] = words[start : start + length]
    bridge = WordRead(1, 0, 0, words.tobytes(), bytes(256))
    target = replace(bridge, acquisition_id=2, pcm=changed.tobytes())
    known = PairMapping(array("i", range(256)), {}, 0)
    unknown = array("i", range(256))
    unknown[64:192] = array("i", [UNKNOWN]) * 128
    return bridge, target, known, PairMapping(unknown, {}, 0, True)


@pytest.mark.parametrize("phase", range(32))
@pytest.mark.parametrize("length", [31, 32, 35])
def test_shared_fragments_are_found_at_every_word_alignment(
    phase: int, length: int
) -> None:
    pair = _pair(64 + phase, length)

    score = _shared_fragment_score(*pair, 0, 0, CancellationToken())

    assert score == (1 if length >= 32 else 0)


@pytest.mark.parametrize("blocked", ["c2_bridge", "c2_target"])
def test_c2_word_breaks_a_shared_fragment(blocked: str) -> None:
    bridge, target, known, unknown = _pair(67, 35)
    flags = bytearray(256)
    flags[80] = 1
    if blocked == "c2_bridge":
        bridge = replace(bridge, flags=bytes(flags))
    else:
        target = replace(target, flags=bytes(flags))

    assert (
        _shared_fragment_score(
            bridge, target, known, unknown, 0, 0, CancellationToken()
        )
        == 0
    )


def test_unknown_bridge_interior_does_not_split_the_raw_matching_run() -> None:
    bridge, target, known, unknown = _pair(67, 35)
    known.positions[70:99] = array("i", [UNKNOWN]) * 29

    assert (
        _shared_fragment_score(
            bridge, target, known, unknown, 0, 0, CancellationToken()
        )
        == 1
    )

    # Without any known coordinate to contribute, the same raw run is useless.
    known.positions[67:102] = array("i", [UNKNOWN]) * 35
    assert (
        _shared_fragment_score(
            bridge, target, known, unknown, 0, 0, CancellationToken()
        )
        == 0
    )


def test_fully_known_target_does_not_need_another_bridge() -> None:
    bridge, target, known, _ = _pair(67, 35)

    assert (
        _shared_fragment_score(bridge, target, known, known, 0, 0, CancellationToken())
        == 0
    )


@pytest.mark.parametrize("offset", [-8, 8])
def test_fragment_ranking_respects_different_original_packet_starts(
    offset: int,
) -> None:
    bridge, target, known, unknown = _pair(67, 35)
    if offset < 0:
        target = replace(
            target, pcm=target.pcm[-offset * 2 :], flags=target.flags[-offset:]
        )
    else:
        target = replace(
            target,
            pcm=b"\xff\xff" * offset + target.pcm,
            flags=bytes(offset) + target.flags,
        )

    assert (
        _shared_fragment_score(
            bridge, target, known, unknown, 0, offset, CancellationToken()
        )
        == 1
    )


def test_fragment_ranking_observes_cancellation() -> None:
    pair = _pair(67, 35)
    cancel = CancellationToken()
    cancel.cancel()

    with pytest.raises(JobCancelled):
        _shared_fragment_score(*pair, 0, 0, cancel)
