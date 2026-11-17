"""Independent candidate synthesis must never become drive agreement."""

import random
import struct
from array import array
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.secure.alignment import Anchor, Candidate
from openaudiocopy.core.extraction.secure.candidate_words import (
    WordCandidates,
    word_candidates,
)
from openaudiocopy.core.extraction.secure.checks import check_recovery
from openaudiocopy.core.extraction.secure.fragments import (
    DELETED,
    UNAVAILABLE,
    UNKNOWN,
    WordRead,
)
from openaudiocopy.core.extraction.secure.positions import MAX_PACKET_WORDS
from openaudiocopy.core.extraction.secure.reconstruction import reconstruct
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
)


def _range(start: int, end: int) -> SampleRange:
    return SampleRange(SampleFramePosition(start), SampleFramePosition(end))


def _read(values: list[int], identity: int, flags: bytes | None = None) -> WordRead:
    return WordRead(
        acquisition_id=identity,
        read_start=0,
        word_offset=0,
        pcm=struct.pack(f"<{len(values)}H", *values),
        flags=bytes(len(values)) if flags is None else flags,
    )


def _candidate(
    reads: tuple[WordRead, ...],
    origins: list[array[int]],
    *,
    count: int = 2,
    first: int = 0,
    frames: int = 1,
) -> WordCandidates:
    return word_candidates(
        count,
        origins,
        reads,
        first,
        _range(700, 700 + frames),
        CancellationToken(),
    )


@pytest.mark.parametrize("expected", [0, 0x1357, 0xFFFF])
def test_distributed_bit_errors_can_propose_an_unobserved_word(expected: int) -> None:
    reads = tuple(_read([expected ^ (1 << bit), 0x2468], bit) for bit in range(16))
    origins = [array("i", [0, 1]) for _ in reads]

    result = _candidate(reads, origins)

    assert result.available == b"\x01\x01"
    assert result.pcm == struct.pack("<HH", expected, 0x2468)
    assert all(read.pcm[:2] != result.pcm[:2] for read in reads)


def test_correlated_bits_can_propose_an_unobserved_wrong_word() -> None:
    reads = tuple(_read([0xFFFF ^ (1 << bit), 0], bit) for bit in range(16))

    result = _candidate(reads, [array("i", [0, 1]) for _ in reads])

    # Availability describes a candidate, not correctness or independent support.
    assert result.pcm == b"\xff\xff\x00\x00"
    assert result.available == b"\x01\x01"
    assert all(read.pcm[:2] != result.pcm[:2] for read in reads)


@pytest.mark.parametrize("bit", range(16))
def test_one_tied_bit_makes_the_whole_word_unavailable(bit: int) -> None:
    reads = (_read([0, 0x3456], 1), _read([1 << bit, 0x3456], 2))

    result = _candidate(reads, [array("i", [0, 1]) for _ in reads])

    assert result.available == b"\x00\x01"
    assert result.pcm[2:] == struct.pack("<H", 0x3456)


def test_c2_excludes_only_the_flagged_candidate_word() -> None:
    reads = (
        _read([0x1234, 0x3456], 1),
        _read([0xFFFF, 0x3456], 2, b"\x01\x00"),
        _read([0xFFFF, 0x3456], 3, b"\xff\x00"),
    )

    result = _candidate(reads, [array("i", [0, 1]) for _ in reads])

    assert result.available == b"\x01\x01"
    assert result.pcm == struct.pack("<HH", 0x1234, 0x3456)


@pytest.mark.parametrize("position", [UNKNOWN, UNAVAILABLE, DELETED])
def test_no_clean_placed_value_leaves_word_unavailable(position: int) -> None:
    reads = (_read([0xFFFF, 0x3456], 1), _read([0xFFFF, 0x3456], 2, b"\x01\x00"))

    result = _candidate(reads, [array("i", [position, 1]), array("i", [0, 1])])

    assert result.available == b"\x00\x01"
    assert result.pcm[2:] == struct.pack("<H", 0x3456)


def test_known_words_keep_their_original_phase() -> None:
    reads = (_read([0xAAAA, 0x1234, 0x5678, 0xBBBB], 1),)

    result = _candidate(reads, [array("i", [1, 2])])

    assert result.available == b"\x01\x01"
    assert result.pcm == struct.pack("<HH", 0x1234, 0x5678)


def test_isolated_completion_is_frozen_and_does_not_mutate_origins() -> None:
    values = [100, 200, 300, 400, 500, 600, 700, 800]
    origin = array("i", [0, UNKNOWN, 2, UNKNOWN, UNKNOWN, 5, 6, 7])
    before = array("i", origin)

    result = _candidate((_read(values, 1),), [origin], count=8, frames=4)

    assert result.available == bytes([1, 1, 1, 0, 0, 1, 1, 1])
    assert result.pcm[:6] == struct.pack("<HHH", 100, 200, 300)
    assert origin == before


@pytest.mark.parametrize(
    ("first", "available", "selected"),
    [
        (-1, [0, 1, 1, 1], {1: 100, 2: 200, 3: 300}),
        (1, [1, 1, 1, 0], {0: 200, 1: 300, 2: 400}),
        (4, [0, 0, 0, 0], {}),
    ],
)
def test_requested_window_clips_output_word_coordinates(
    first: int, available: list[int], selected: dict[int, int]
) -> None:
    result = _candidate(
        (_read([100, 200, 300, 400], 1),),
        [array("i", [0, 1, 2, 3])],
        count=4,
        first=first,
        frames=2,
    )

    assert len(result.pcm) == 8
    assert result.available == bytes(available)
    for word, value in selected.items():
        assert struct.unpack_from("<H", result.pcm, word * 2)[0] == value


def test_pre_cancelled_candidate_preparation_stops() -> None:
    cancel = CancellationToken()
    cancel.cancel()

    with pytest.raises(JobCancelled):
        word_candidates(
            2,
            [array("i", [0, 1])],
            (_read([1, 2], 1),),
            0,
            _range(0, 1),
            cancel,
        )


def test_duplicate_acquisitions_are_rejected_in_candidate_preparation() -> None:
    reads = (_read([0, 0], 5), _read([0, 0], 5))

    with pytest.raises(ValueError, match="acquisition"):
        _candidate(reads, [array("i", [0, 1]) for _ in reads])


@pytest.mark.parametrize("count", [-1, MAX_PACKET_WORDS + 1])
def test_candidate_word_count_is_bounded(count: int) -> None:
    with pytest.raises(ValueError):
        _candidate((_read([1, 2], 1),), [array("i", [0, 1])], count=count)


def test_short_origin_and_out_of_packet_positions_supply_no_value() -> None:
    reads = (_read([1, 2], 1), _read([3, 4], 2))

    result = _candidate(reads, [array("i", [2, 3]), array("i")])

    assert result.available == bytes(2)


def test_cancellation_is_checked_during_candidate_work() -> None:
    class MidwayCancellation(CancellationToken):
        checks = 0

        def check(self) -> None:
            self.checks += 1
            if self.checks == 5:
                self.cancel()
            super().check()

    cancel = MidwayCancellation()
    with pytest.raises(JobCancelled):
        word_candidates(
            600,
            [array("i", range(600))],
            (_read(list(range(600)), 1),),
            0,
            _range(0, 300),
            cancel,
        )
    assert cancel.checks == 5


@pytest.mark.parametrize("fault", ["clean", "bits", "wrong_bits", "tie", "majority"])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("check", [False, True])
def test_candidate_preparation_preserves_ordinary_reconstruction(
    fault: str, reverse: bool, check: bool
) -> None:
    values = random.Random(98311).sample(range(1, 65535), 1764)
    blocks = []
    for identity in range(16):
        changed = values.copy()
        if fault in ("bits", "wrong_bits"):
            changed[220] ^= 1 << identity
            if fault == "wrong_bits":
                changed[220] ^= 0xFFFF
        elif (fault == "tie" and identity < 8) or (
            fault == "majority" and identity < 9
        ):
            changed[220] ^= 1
        blocks.append(
            ReadBlock(
                media_id="candidate-words-verifier",
                start=SectorAddress(0),
                pcm=struct.pack("<1764H", *changed),
                acquisition_id=identity + 1,
                fresh=True,
            )
        )
    if reverse:
        blocks.reverse()
    before = tuple(blocks)
    wanted = _range(0, 588)

    if check:
        candidates = [Candidate(block.pcm[:2352]) for block in blocks]
        baseline = check_recovery(
            blocks, candidates, wanted, None, CancellationToken(), required=6
        )
        prepared = check_recovery(
            blocks,
            candidates,
            wanted,
            None,
            CancellationToken(),
            required=6,
            prepare_candidate=True,
        )
    else:
        baseline = reconstruct(blocks, wanted, None, 6, CancellationToken())
        prepared = reconstruct(
            blocks, wanted, None, 6, CancellationToken(), prepare_candidate=True
        )

    assert baseline.candidate is None
    assert replace(prepared, candidate=None) == baseline
    assert tuple(blocks) == before
    candidate = prepared.candidate
    if fault in ("bits", "wrong_bits"):
        assert candidate is not None
        assert candidate.available[220]
        word = struct.unpack_from("<H", candidate.pcm, 440)[0]
        assert word == (values[220] ^ (0xFFFF if fault == "wrong_bits" else 0))
        assert any(
            span.start <= 110 < span.end for span in prepared.agreement.unresolved
        )
    elif fault == "tie":
        assert candidate is not None
        assert not candidate.available[220]


@pytest.mark.parametrize("word_shift", [0, 1, 2])
@pytest.mark.parametrize("anchor_kind", ["known", "absent", "wrong", "c2"])
def test_inherited_reads_need_a_clean_known_coordinate_before_voting(
    word_shift: int, anchor_kind: str
) -> None:
    values = random.Random(620177).sample(range(1, 65535), 3528)
    pcm = struct.pack("<3528H", *values)
    shifted = bytes(word_shift * 2) + pcm[: len(pcm) - word_shift * 2]
    flags = None
    if anchor_kind == "c2":
        flags = bytes([0xF]) * 590 + bytes(1764 - 590)
    observations = [
        ReadBlock("inherited-verifier", SectorAddress(0), shifted, i + 1, True, flags)
        for i in range(16)
    ]
    anchor = None
    if anchor_kind in ("known", "c2"):
        anchor = Anchor(SampleFramePosition(0), pcm[:2352])
    elif anchor_kind == "wrong":
        anchor = Anchor(SampleFramePosition(0), bytes(2352))

    result = check_recovery(
        observations,
        [Candidate(pcm=block.pcm[2352:4704]) for block in observations],
        _range(588, 1176),
        anchor,
        CancellationToken(),
        align_reads=False,
        required=6,
        inherited_reads=16,
    )

    if anchor_kind == "known":
        assert result.agreement.pcm == pcm[2352:4704]
        assert result.sources
    else:
        assert result.agreement.pcm is None
        assert result.agreement.unresolved == (_range(0, 588),)


@pytest.mark.parametrize("fresh", [8, 9])
def test_fresh_child_start_still_needs_strict_majority_over_inherited_reads(
    fresh: int,
) -> None:
    pcm = random.Random(92351).randbytes(7056)
    observations = [
        ReadBlock("inherited-verifier", SectorAddress(0), pcm, i + 1, True)
        for i in range(16)
    ]

    result = reconstruct(
        observations,
        _range(588, 1176),
        None,
        6,
        CancellationToken(),
        nominal_reads_from=16 - fresh,
    )

    assert result.agreement.pcm == (pcm[2352:4704] if fresh == 9 else None)


def test_late_anchor_preserves_clean_fragment_from_the_previous_search_grid() -> None:
    pcm = random.Random(119921).randbytes(2352 * 2)
    flags = bytearray([15]) * 1176
    flags[28:44] = bytes(16)
    observations = [
        ReadBlock("late-grid", SectorAddress(0), pcm, i + 1, True, bytes(flags))
        for i in range(16)
    ]
    anchor = Anchor(SampleFramePosition(20), pcm[80:2352])

    result = check_recovery(
        observations,
        [Candidate(pcm[:2352], bytes(flags[:588])) for _ in observations],
        _range(0, 588),
        anchor,
        CancellationToken(),
        required=6,
        inherited_reads=16,
        prepare_candidate=True,
    )

    assert result.agreement.unresolved == (_range(0, 28), _range(44, 588))
    assert len(result.agreement.confirmed) == 1
    assert result.agreement.confirmed[0].start == 28
    assert result.agreement.confirmed[0].pcm == pcm[28 * 4 : 44 * 4]
    assert result.sources
    for span in result.sources:
        assert 28 <= span.source.start < span.source.end <= 44
        for original in span.observations:
            assert original.word_offset == span.source.start * 2
    assert result.candidate is not None
    assert not any(result.candidate.available[:56])
    assert not any(result.candidate.available[88:])


@pytest.mark.parametrize("later", [20, 37])
@pytest.mark.parametrize("word_shift", [-3, -1, 1, 3])
def test_late_anchor_keeps_odd_word_phase_and_never_proposes_the_prefix(
    later: int, word_shift: int
) -> None:
    pcm = random.Random(712713).randbytes(2352 * 2)
    if word_shift > 0:
        shifted = bytes(word_shift * 2) + pcm[: -word_shift * 2]
    else:
        shifted = pcm[-word_shift * 2 :] + bytes(-word_shift * 2)
    observations = [
        ReadBlock("late-phase", SectorAddress(0), shifted, i + 1, True)
        for i in range(16)
    ]
    anchor = Anchor(SampleFramePosition(later), pcm[later * 4 : 2352])

    result = check_recovery(
        observations,
        [Candidate(shifted[:2352]) for _ in observations],
        _range(0, 588),
        anchor,
        CancellationToken(),
        required=6,
        inherited_reads=16,
        prepare_candidate=True,
    )

    assert result.agreement.unresolved == (_range(0, later),)
    assert len(result.agreement.confirmed) == 1
    assert result.agreement.confirmed[0].pcm == pcm[later * 4 : 2352]
    assert result.candidate is not None
    assert not any(result.candidate.available[: later * 2])
    for span in result.sources:
        assert span.source.start >= later
        for original in span.observations:
            assert original.word_offset == span.source.start * 2 + word_shift
