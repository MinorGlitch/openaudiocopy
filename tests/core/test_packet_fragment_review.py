"""Independent bounds and adversarial checks for supported whole-packet placement."""

import random
from array import array
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.secure import placement
from openaudiocopy.core.extraction.secure.alignment import Anchor, align_read
from openaudiocopy.core.extraction.secure.checks import check_recovery
from openaudiocopy.core.extraction.secure.fragments import (
    UNKNOWN,
    PairMapping,
    WordRead,
)
from openaudiocopy.core.extraction.secure.start_alignment import (
    StartAlignedReads,
    locate_fragment,
    word_read,
)
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
)

KEY = random.Random(30197).randbytes(64)


def original(pcm: bytes, flags: bytes | None = None, identity: int = 1) -> ReadBlock:
    return ReadBlock("packet-review", SectorAddress(0), pcm, identity, True, flags)


def packet_match(block: ReadBlock, key: bytes, cancel: CancellationToken) -> int | None:
    source = original(KEY, identity=1000)
    reference = placement.ReferenceRead(source, word_read(source, 0), 0)
    return placement.match_fragment(reference, word_read(block, 0), 0, key, cancel)


def with_key(word: int, words: int = 10000) -> ReadBlock:
    data = bytearray(random.Random(77131).randbytes(words * 2))
    data[word * 2 : word * 2 + len(KEY)] = KEY
    return original(bytes(data), bytes(words // 2))


@pytest.mark.parametrize("word", [0, 1, 3001, 9968])
def test_unique_packet_fragment_keeps_word_phase_and_packet_edges(word: int) -> None:
    block = with_key(word)
    assert packet_match(block, KEY, CancellationToken()) == word
    if word > 1176:
        assert locate_fragment(block, KEY, 0, CancellationToken()) is None


@pytest.mark.parametrize("flag_first", [False, True])
def test_flagged_duplicate_still_prevents_a_unique_packet_location(
    flag_first: bool,
) -> None:
    block = with_key(3001)
    pcm = bytearray(block.pcm)
    pcm[7001 * 2 : 7001 * 2 + len(KEY)] = KEY
    flags = bytearray(len(pcm) // 4)
    flagged_word = 3001 if flag_first else 7001
    flags[flagged_word // 2] = 3
    block = replace(block, pcm=bytes(pcm), c2_masks=bytes(flags))
    assert packet_match(block, KEY, CancellationToken()) is None


@pytest.mark.parametrize(
    ("frame", "mask", "refused"),
    [(0, 12, False), (0, 3, True), (16, 3, False), (16, 12, True)],
)
def test_c2_masks_follow_actual_odd_word_fragment_boundaries(
    frame: int,
    mask: int,
    refused: bool,
) -> None:
    block = with_key(1)
    flags = bytearray(len(block.pcm) // 4)
    flags[frame] = mask
    block = replace(block, c2_masks=bytes(flags))
    assert packet_match(block, KEY, CancellationToken()) == (None if refused else 1)


def test_an_odd_byte_occurrence_does_not_compete_with_an_original_word_location() -> (
    None
):
    block = with_key(3001)
    pcm = bytearray(block.pcm)
    pcm[1001 : 1001 + len(KEY)] = KEY
    assert (
        packet_match(replace(block, pcm=bytes(pcm)), KEY, CancellationToken()) == 3001
    )


def test_fragment_larger_than_packet_and_invalid_keys_cannot_locate() -> None:
    block = original(bytes(32))
    for key in (KEY, b"", b"abc"):
        assert packet_match(block, key, CancellationToken()) is None


def test_cancellation_between_occurrences_stops_without_a_location(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    block = with_key(3001)
    token = CancellationToken()
    calls = 0
    check = token.check

    def interrupt() -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            token.cancel()
        check()

    monkeypatch.setattr(token, "check", interrupt)
    with pytest.raises(JobCancelled):
        packet_match(block, KEY, token)
    assert calls == 2


@pytest.mark.parametrize(
    ("supporters", "total", "qualifies"),
    [(5, 9, False), (6, 11, True), (6, 12, False), (9, 17, True)],
)
def test_packet_search_anchors_need_existing_floor_and_full_electorate_majority(
    supporters: int,
    total: int,
    qualifies: bool,
) -> None:
    pcm = random.Random(80217).randbytes(512 * 2)
    reads = tuple(WordRead(i + 1, 0, 0, pcm, bytes(512)) for i in range(supporters))
    maps = [PairMapping(array("i", range(512)), {}, 0) for _ in reads]
    aligned = StartAlignedReads(reads, 0, total - supporters)
    anchors = placement.supported_fragments(
        aligned, maps, total, 6, CancellationToken()
    )
    assert bool(anchors) is qualifies


@pytest.mark.parametrize("cancel_last", [False, True])
def test_later_far_anchor_is_checked_after_four_mapping_seeds(
    monkeypatch: pytest.MonkeyPatch,
    cancel_last: bool,
) -> None:
    pcm = random.Random(192037).randbytes(512 * 2)
    reference = WordRead(1, 0, 0, pcm, bytes(512))
    observed = (
        random.Random(29104).randbytes(5000 * 2)
        + pcm
        + random.Random(29105).randbytes(1500 * 2)
    )
    block = original(observed, bytes(len(observed) // 4))
    anchors = tuple(
        (index, pcm[index * 2 : (index + 32) * 2]) for index in (0, 64, 128, 192, 256)
    )
    reference_read = placement.ReferenceRead(original(pcm), reference, 0)
    calls = []
    token = CancellationToken()
    packet_search = placement.match_fragment
    searches = 0

    def locate(
        reference: placement.ReferenceRead,
        observed: WordRead,
        index: int,
        key: bytes,
        cancel: CancellationToken,
    ) -> int | None:
        nonlocal searches
        searches += 1
        if cancel_last and searches == 5:
            cancel.cancel()
        return packet_search(reference, observed, index, key, cancel)

    def mapped(
        reference: WordRead,
        observed: WordRead,
        a: int,
        b: int,
        cancel: CancellationToken,
    ) -> PairMapping:
        cancel.check()
        calls.append(a)
        assert b == a + 5000
        positions = array("i", [UNKNOWN]) * reference.words
        positions[a : a + 32] = array("i", range(b, b + 32))
        # A prior map constrained the later anchor to a different original
        # position. Even after exhausting mapping seeds, that conflict matters.
        positions[256:288] = array("i", range(6000, 6032))
        return PairMapping(positions, {}, 0)

    monkeypatch.setattr(placement, "match_fragment", locate)
    monkeypatch.setattr(placement, "map_from_fragment", mapped)
    before = block
    if cancel_last:
        with pytest.raises(JobCancelled):
            placement.refine_read(block, reference_read, anchors, token)
    else:
        result = placement.refine_read(block, reference_read, anchors, token)
        assert result.conflicting and result.mapping is None
        assert result.ordering_conflicts == ((0, 512),)
    assert calls == [0, 64, 128, 192]
    assert searches == 5
    assert block == before


def test_challenged_anchor_cannot_validate_itself_through_whole_packet_search(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    anchor_pcm = random.Random(10971).randbytes(1400 * 4)
    rival_pcm = random.Random(197012).randbytes(2400 * 4)
    blocks = [original(anchor_pcm, identity=i + 1) for i in range(7)] + [
        original(rival_pcm + anchor_pcm, identity=i + 8) for i in range(6)
    ]
    anchor = Anchor(SampleFramePosition(0), anchor_pcm[: 588 * 4])
    wanted = SampleRange(SampleFramePosition(588), SampleFramePosition(1176))
    token = CancellationToken()
    candidates = [
        item
        for block in blocks
        if (item := align_read(block, wanted, anchor, 588, token)) is not None
    ]
    monkeypatch.setattr(
        placement,
        "match_fragment",
        lambda *_: pytest.fail("Challenged anchor reached packet search"),
    )
    result = check_recovery(
        blocks, candidates, wanted, anchor, token, inherited_reads=len(blocks)
    )
    assert result.anchor_conflict
    assert not result.agreement.confirmed
