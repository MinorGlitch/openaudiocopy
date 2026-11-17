"""Local agreement is independent of damage elsewhere in the read window."""

import random
from array import array
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.secure.agreement import compare_reads
from openaudiocopy.core.extraction.secure.alignment import Candidate
from openaudiocopy.core.extraction.secure.confirmed import ConfirmedAudio
from openaudiocopy.core.extraction.secure.fragments import (
    UNAVAILABLE,
    UNKNOWN,
    PairMapping,
    WordRead,
)
from openaudiocopy.core.extraction.secure.frame_sources import select_frames
from openaudiocopy.core.extraction.secure.word_order import order_words
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange


def extent(first: int, last: int) -> SampleRange:
    return SampleRange(SampleFramePosition(first), SampleFramePosition(last))


@pytest.mark.parametrize("count", [2, 3, 4, 5, 6])
@pytest.mark.parametrize("frames", [1, 127, 128, 129, 256, 257])
def test_uncontested_audio_has_the_same_rule_in_every_selection_path(
    count: int, frames: int
) -> None:
    pcm = random.Random(frames).randbytes(frames * 4)
    reads = tuple(WordRead(i, 0, 0, pcm, bytes(frames * 2)) for i in range(count))
    maps = [PairMapping(array("i", range(frames * 2)), {}, 0) for _ in reads]
    cancel = CancellationToken()

    positional = compare_reads([Candidate(pcm, None)] * count, frames, 6, cancel)
    words, origins = order_words(reads, maps, frames * 2, 6, cancel)
    reconstructed, sources = select_frames(
        words, origins, reads, 0, extent(0, frames), 6, cancel
    )

    expected = pcm if count >= 3 else None
    assert positional.pcm == reconstructed.pcm == expected
    assert words == (frames * 2 if count >= 3 else 0)
    assert all(len(span.observations) == count for span in sources)


@pytest.mark.parametrize("support", [2, 3, 5, 6])
@pytest.mark.parametrize("other", ["c2", "eof", "unknown", "unplaced", "different"])
def test_excluded_observations_and_unresolved_observations_are_distinct(
    support: int, other: str
) -> None:
    pcm = random.Random(27).randbytes(4 * 129)
    reads = [WordRead(i, 0, 0, pcm, bytes(258)) for i in range(support)]
    origins = [array("i", range(258)) for _ in reads]
    candidates = [Candidate(pcm, None) for _ in reads]
    unplaced = 0
    if other == "unplaced":
        unplaced = 1
    else:
        extra = WordRead(support, 0, 0, pcm, bytes(258))
        positions = array("i", range(258))
        if other == "c2":
            extra = replace(extra, flags=b"\x01" * 258)
            candidates.append(Candidate(pcm, b"\x01" * 129))
        elif other == "eof":
            positions = array("i", [UNAVAILABLE] * 258)
        elif other == "unknown":
            positions = array("i", [UNKNOWN] * 258)
        else:
            extra = replace(extra, pcm=bytes(value ^ 1 for value in pcm))
            candidates.append(Candidate(extra.pcm, None))
        reads.append(extra)
        origins.append(positions)

    cancel = CancellationToken()
    agreement, _ = select_frames(
        258,
        origins,
        tuple(reads),
        0,
        extent(0, 129),
        6,
        cancel,
        unplaced_reads=unplaced,
    )
    expected = support >= (3 if other in ("c2", "eof") else 6)
    assert (agreement.pcm == pcm) == expected
    positional = compare_reads(
        candidates,
        129,
        6,
        cancel,
        unplaced_reads=int(other in ("unplaced", "unknown")),
    )
    assert (positional.pcm == pcm) == expected


@pytest.mark.parametrize("count", [3, 5, 6])
def test_ordering_conflict_needs_recovery_even_when_values_agree(count: int) -> None:
    pcm = random.Random(58).randbytes(257 * 4)
    conflict = (extent(128, 129),)
    reads = tuple(WordRead(i, 0, 0, pcm, bytes(514)) for i in range(count))
    origins = [array("i", range(514)) for _ in reads]
    cancel = CancellationToken()
    positional = compare_reads(
        [Candidate(pcm, None)] * count,
        257,
        6,
        cancel,
        ordering_conflicts=conflict,
    )
    reconstructed, _ = select_frames(
        514,
        origins,
        reads,
        0,
        extent(0, 257),
        6,
        cancel,
        ordering_conflicts=conflict,
    )
    assert (
        positional.unresolved
        == reconstructed.unresolved
        == (conflict if count < 6 else ())
    )
    assert positional.ordering_conflicts == reconstructed.ordering_conflicts == conflict
    maps = [PairMapping(origin, {}, 0) for origin in origins]
    words, _ = order_words(
        reads, maps, 514, 6, cancel, ordering_conflicts=((256, 258),)
    )
    assert words == (256 if count < 6 else 514)


def test_damage_at_one_position_does_not_raise_the_floor_for_its_neighbors() -> None:
    pcm = random.Random(4).randbytes(257 * 4)
    changed = bytearray(pcm)
    changed[128 * 4] ^= 1
    candidates = [Candidate(pcm, None)] * 3 + [Candidate(bytes(changed), None)]
    result = compare_reads(candidates, 257, 6, CancellationToken())
    assert result.unresolved == (extent(128, 129),)
    assert [portion.pcm for portion in result.confirmed] == [pcm[:512], pcm[516:]]


def test_later_conflict_withdraws_previously_uncontested_audio() -> None:
    pcm = b"\x12\x34\x56\x78"
    candidates = [Candidate(pcm, None)] * 3
    confirmed = ConfirmedAudio(extent(0, 1), ())
    first = compare_reads(candidates, 1, 6, CancellationToken())
    confirmed.update(first)
    assert confirmed.agreement().pcm == pcm

    candidates.append(Candidate(b"\x12\x34\x56\x79", None))
    disputed = compare_reads(candidates, 1, 6, CancellationToken())
    changes = confirmed.update(disputed)
    assert changes.withdrawn == (extent(0, 1),)
    assert confirmed.agreement().pcm is None


def test_wrong_majority_is_still_reported_as_conflicting() -> None:
    candidates = [Candidate(b"wrong"[:4], None)] * 6
    candidates += [Candidate(b"good", None)] * 5
    result = compare_reads(candidates, 1, 6, CancellationToken())
    assert result.pcm == b"wron"
    assert result.conflicting_ranges == (extent(0, 1),)
