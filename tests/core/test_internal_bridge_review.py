"""Independent checks for detached original-read matching fragments."""

import random
from array import array
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.secure import bridges, fragments, reconstruction
from openaudiocopy.core.extraction.secure.fragments import (
    UNAVAILABLE,
    UNKNOWN,
    PairMapping,
    WordRead,
    map_from_fragment,
    map_read,
)
from openaudiocopy.core.extraction.secure.positions import word_positions
from openaudiocopy.core.extraction.secure.start_alignment import (
    locate_fragment,
    locate_word_fragment,
    word_read,
)
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
)


def _audio() -> bytes:
    return random.Random(657213).randbytes(5880 * 2)


def _damaged_target(pcm: bytes) -> bytes:
    changed = bytearray(pcm)
    for word in range(900, 1800, 4):
        if 1201 <= word < 1236 or 1280 <= word < 1315:
            continue
        changed[word * 2] ^= 0x52
    return bytes(changed)


def _reads() -> tuple[bytes, list[ReadBlock]]:
    expected = _audio()
    blocks = []
    for index in range(16):
        pcm = bytearray(expected)
        if index < 7:
            for word in (1250, 2000):
                pcm[word * 2] ^= 0x63
        elif index < 14:
            pcm[(2500 + index * 7) * 2] ^= 0x29
        else:
            pcm[:] = _damaged_target(expected)
        blocks.append(
            ReadBlock(
                "independent-internal-bridge",
                SectorAddress(0),
                bytes(pcm),
                index + 1,
                True,
            )
        )
    return expected, blocks


def test_internal_fragment_supplies_the_missing_ninth_original_vote(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Keep this integration case dependent on extending an internal bridge;
    # exact-island pair mapping now has its own path through these originals.
    monkeypatch.setattr(fragments, "_matching_pieces", lambda *args: [])
    expected, blocks = _reads()
    before_blocks = tuple(blocks)
    wanted = SampleRange(SampleFramePosition(0), SampleFramePosition(2352))

    def unchanged(
        bridge: WordRead,
        target: WordRead,
        bridge_map: PairMapping,
        target_map: PairMapping,
        pair: PairMapping,
        bridge_offset: int,
        target_offset: int,
        cancel: CancellationToken,
        *,
        ordered_prefix: int,
    ) -> PairMapping:
        return pair

    with monkeypatch.context() as context:
        context.setattr(bridges, "_extend_pair", unchanged)
        before = reconstruction.reconstruct(
            blocks, wanted, None, 6, CancellationToken()
        )
    after = reconstruction.reconstruct(blocks, wanted, None, 6, CancellationToken())

    assert before.agreement.unresolved == (
        SampleRange(SampleFramePosition(625), SampleFramePosition(626)),
    )
    assert after.agreement.pcm == expected[: wanted.frames * 4]
    assert tuple(blocks) == before_blocks


def test_internal_fragment_does_not_remove_unplaced_reads_from_the_threshold() -> None:
    expected, blocks = _reads()
    rng = random.Random(59171)
    blocks.extend(
        ReadBlock(
            "independent-internal-bridge",
            SectorAddress(0),
            rng.randbytes(len(expected)),
            index,
            True,
        )
        for index in range(17, 25)
    )
    result = reconstruction.reconstruct(
        blocks,
        SampleRange(SampleFramePosition(0), SampleFramePosition(2352)),
        None,
        6,
        CancellationToken(),
    )

    assert result.agreement.pcm is None
    assert any(span.start <= 625 < span.end for span in result.agreement.unresolved)
    assert all(
        part.pcm == expected[part.start * 4 : (part.start + part.frames) * 4]
        for part in result.agreement.confirmed
    )


def _pair() -> tuple[WordRead, WordRead, PairMapping, PairMapping]:
    pcm = _audio()
    bridge = WordRead(1, 0, 0, pcm, bytes(len(pcm) // 2))
    target = replace(bridge, acquisition_id=2, pcm=_damaged_target(pcm))
    # Supply an incomplete starting map to the bridge under test. Subsequent
    # extension uses the ordinary mapper, including its exact-island search.
    with pytest.MonkeyPatch.context() as context:
        context.setattr(fragments, "_matching_pieces", lambda *args: [])
        original = map_read(bridge, target, CancellationToken())
    assert original.positions[1250] == UNKNOWN
    identity = PairMapping(word_positions(0, bridge.words), {}, 0)
    return bridge, target, identity, original


def test_actual_detached_shift_cannot_be_composed_as_substitutions() -> None:
    rng = random.Random(113581)
    words = [rng.randrange(65536) for _ in range(2000)]
    changed = words.copy()
    changed[600:600] = [0x1234, 0x9876]
    del changed[1102:1104]
    for position in range(300, 780, 4):
        changed[position] ^= 0x52
    for position in range(902, 1300, 4):
        changed[position] ^= 0x81
    bridge = WordRead(1, 0, 0, array("H", words).tobytes(), bytes(2000))
    target = replace(bridge, acquisition_id=2, pcm=array("H", changed).tobytes())
    cancel = CancellationToken()
    original = map_read(bridge, target, cancel)
    detached = map_from_fragment(bridge, target, 800, 802, cancel)
    identity = PairMapping(word_positions(0, 2000), {}, 0)

    assert bridges._offset(original, cancel) == 0
    assert bridges._offset(detached, cancel) == 2
    assert not detached.discontinuities and not detached.insertions
    assert detached.positions[0] == UNKNOWN
    result = bridges._extend_pair(
        bridge,
        target,
        identity,
        original,
        original,
        0,
        0,
        cancel,
        ordered_prefix=bridge.words,
    )

    assert result.positions[800] == UNKNOWN
    assert all(
        position < 0 or position == index
        for index, position in enumerate(result.positions)
    )


@pytest.mark.parametrize("unusable", ("repeated", "c2"))
def test_internal_anchors_need_unique_clean_target_fragments(
    unusable: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Check the internal anchors themselves, without placement from the other
    # unique short islands surrounding the repeated or flagged fragments.
    monkeypatch.setattr(fragments, "_matching_pieces", lambda *args: [])
    bridge, target, identity, original = _pair()
    pcm = bytearray(target.pcm)
    flags = bytearray(target.flags)
    if unusable == "repeated":
        pcm[1500 * 2 : 1535 * 2] = pcm[1201 * 2 : 1236 * 2]
        pcm[1600 * 2 : 1639 * 2] = pcm[1277 * 2 : 1316 * 2]
    else:
        flags[1201:1315] = bytes([1]) * 114
    target = replace(target, pcm=bytes(pcm), flags=bytes(flags))
    result = bridges._extend_pair(
        bridge,
        target,
        identity,
        original,
        original,
        0,
        0,
        CancellationToken(),
        ordered_prefix=bridge.words,
    )

    assert result.positions[1250] == UNKNOWN


def test_a_later_unavailable_anchor_blocks_an_earlier_internal_seed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bridge, target, identity, original = _pair()
    positions = array("i", original.positions)
    positions[1280] = UNAVAILABLE
    pair = replace(original, positions=positions)
    assert bridges._offset(pair, CancellationToken()) == 0

    def unexpected(*args: object, **kwargs: object) -> PairMapping:
        pytest.fail("All located anchors must be checked before mapping the first")

    monkeypatch.setattr(bridges, "map_from_fragment", unexpected)
    result = bridges._extend_pair(
        bridge,
        target,
        identity,
        original,
        pair,
        0,
        0,
        CancellationToken(),
        ordered_prefix=bridge.words,
    )

    assert replace(result, ordering_conflicts=pair.ordering_conflicts) == pair
    assert result.ordering_conflicts == ((0, bridge.words),)


@pytest.mark.parametrize("conflicting", (False, True))
def test_settled_ordinary_bridges_skip_internal_searches(
    conflicting: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bridge, target, identity, _ = _pair()
    positions = word_positions(0, bridge.words)
    positions[64:] = array("i", [UNKNOWN]) * (bridge.words - 64)
    original = PairMapping(positions, {}, 0, True)
    reads = (bridge, replace(bridge, acquisition_id=3), target)
    mappings = [identity, identity, original]
    expected = word_positions(0, bridge.words)
    if conflicting:
        expected = word_positions(2, bridge.words + 2)
    pair = PairMapping(expected, {}, 0)

    def selected(*args: object) -> list[int]:
        return [1]

    def mapped(*args: object) -> PairMapping:
        return pair

    def unexpected(*args: object, **kwargs: object) -> PairMapping:
        pytest.fail("An ordinary conflict or complete mapping settles this read")

    monkeypatch.setattr(bridges, "_rank_bridges", selected)
    monkeypatch.setattr(bridges, "map_read", mapped)
    monkeypatch.setattr(bridges, "_extend_pair", unexpected)
    result = bridges.bridge_partial_maps(reads, mappings, CancellationToken())

    assert result[-1].positions == (positions if conflicting else identity.positions)
    assert original.positions == positions


def test_an_odd_word_crop_keeps_an_established_negative_offset() -> None:
    bridge, target, identity, original = _pair()
    target = replace(target, word_offset=1, pcm=target.pcm[2:], flags=target.flags[1:])
    positions = array(
        "i",
        (p - 1 if p > 0 else UNAVAILABLE if p == 0 else p for p in original.positions),
    )
    original = replace(original, positions=positions)
    result = bridges._extend_pair(
        bridge,
        target,
        identity,
        original,
        original,
        0,
        -1,
        CancellationToken(),
        ordered_prefix=bridge.words,
    )

    assert bridges._offset(result, CancellationToken()) == -1
    assert result.positions[1250] == 1249


@pytest.mark.parametrize("both_flagged", (False, True))
def test_cropped_word_lookup_keeps_original_stereo_c2_flags(both_flagged: bool) -> None:
    pcm = bytearray(_audio())
    key = bytes(pcm[199 * 2 : 231 * 2])
    pcm[399 * 2 : 431 * 2] = key
    flags = bytearray(len(pcm) // 4)
    flags[99:116] = bytes([0xF]) * 17
    if both_flagged:
        flags[199:216] = bytes([0xF]) * 17
    block = ReadBlock("odd-crop", SectorAddress(0), bytes(pcm), 1, True, bytes(flags))
    read = word_read(block, 1)

    raw = locate_fragment(block, key, 199, CancellationToken())
    cropped = locate_word_fragment(read, key, 198, CancellationToken())

    assert raw == (None if both_flagged else 399)
    assert cropped == (None if both_flagged else 398)
