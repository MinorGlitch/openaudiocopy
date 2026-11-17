"""Internal original fragments can place a small island beyond dense damage."""

import random
from array import array
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.extraction.secure import bridges, fragments
from openaudiocopy.core.extraction.secure.fragments import (
    SYNC_WORDS,
    UNKNOWN,
    PairMapping,
    WordRead,
    map_from_fragment,
)
from openaudiocopy.core.extraction.secure.positions import word_positions
from openaudiocopy.core.extraction.secure.reader import SecureReader
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.recovery import RecoveryQuality, SecureSettings
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.devices.virtual import (
    FaultKind,
    MemoryPcm,
    ReadFault,
    VirtualDrive,
)

WORDS = 5880


def _read(number: int, words: list[int]) -> WordRead:
    return WordRead(number, 0, 0, array("H", words).tobytes(), bytes(len(words)))


def _fixture(
    offset: int = 0,
) -> tuple[WordRead, WordRead, PairMapping, PairMapping]:
    rng = random.Random(90123)
    words = [rng.randrange(65536) for _ in range(WORDS)]
    changed = words.copy()
    for position in range(800, 2100, 4):
        if not (1203 <= position < 1238 or 1282 <= position < 1317):
            changed[position] ^= 0x57

    reference = _read(1, words)
    target = _read(2, [0x3412] * offset + changed)
    identity = PairMapping(word_positions(0, WORDS), {}, 0)
    # Isolate internal bridge extension from additional exact-island placement.
    # Only the starting fixture is restricted; extension runs normally.
    with pytest.MonkeyPatch.context() as context:
        context.setattr(fragments, "_matching_pieces", lambda *args: [])
        original = map_from_fragment(reference, target, 0, offset, CancellationToken())
    assert original.positions[1250] == UNKNOWN
    return reference, target, identity, original


@pytest.mark.parametrize("offset", [0, 1, 5])
def test_internal_fragment_preserves_original_offset_and_damaged_interiors(
    offset: int,
) -> None:
    bridge, target, identity, original = _fixture(offset)
    before = array("i", original.positions)
    assert original.positions[1250] == UNKNOWN

    result = bridges._extend_pair(
        bridge,
        target,
        identity,
        original,
        original,
        0,
        offset,
        CancellationToken(),
        ordered_prefix=bridge.words,
    )

    assert result.positions[1201:1320] == word_positions(1201 + offset, 1320 + offset)
    assert result.positions[900] == result.positions[2000] == UNKNOWN
    assert bridges._offset(result, CancellationToken()) == offset
    assert original.positions == before
    assert all(
        result.positions[index] == position
        for index, position in enumerate(before)
        if position != UNKNOWN
    )


@pytest.mark.parametrize("flagged", ["bridge", "target"])
def test_c2_marked_internal_fragments_cannot_place_the_island(flagged: str) -> None:
    bridge, target, identity, original = _fixture()
    flags = bytearray(WORDS)
    flags[1200:1320] = b"\x01" * 120
    if flagged == "bridge":
        bridge = replace(bridge, flags=bytes(flags))
    else:
        target = replace(target, flags=bytes(flags))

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

    assert all(position == UNKNOWN for position in result.positions[1201:1320])


@pytest.mark.parametrize("repeated", ["bridge", "target"])
def test_repeated_internal_keys_do_not_choose_a_placement(
    repeated: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Other unique short islands can now establish the same placement. Restrict
    # this check to whether the repeated internal keys select a position.
    monkeypatch.setattr(fragments, "_matching_pieces", lambda *args: [])
    bridge, target, identity, original = _fixture()
    source = bridge if repeated == "bridge" else target
    pcm = bytearray(source.pcm)
    for start in (1201, 1281):
        pcm[(start + 500) * 2 : (start + 539) * 2] = source.pcm[
            start * 2 : (start + 39) * 2
        ]
    if repeated == "bridge":
        bridge = replace(bridge, pcm=bytes(pcm))
    else:
        target = replace(target, pcm=bytes(pcm))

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


def test_detached_internal_mapping_cannot_add_a_hidden_sample_slip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bridge, target, identity, original = _fixture()
    shifted = PairMapping(array("i", [UNKNOWN]) * WORDS, {}, 0, True)
    shifted.positions[1201:1320] = word_positions(1203, 1322)
    monkeypatch.setattr(bridges, "map_from_fragment", lambda *args: shifted)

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

    assert result is original


def test_internal_search_checks_each_originally_qualified_seed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bridge, target, identity, original = _fixture()
    mapper = bridges.map_from_fragment
    seeds = []

    def record(
        reference: WordRead,
        observed: WordRead,
        reference_start: int,
        observed_start: int,
        cancel: CancellationToken,
    ) -> PairMapping:
        seeds.append((reference_start, observed_start))
        return mapper(reference, observed, reference_start, observed_start, cancel)

    monkeypatch.setattr(bridges, "map_from_fragment", record)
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
    assert result.positions[1250] >= 0
    assert len(seeds) > 1
    assert len(seeds) == len(set(seeds))
    assert all(UNKNOWN in original.positions[a : a + SYNC_WORDS] for a, _ in seeds)


def test_excess_internal_candidates_decline_extension() -> None:
    rng = random.Random(11393)
    words = [rng.randrange(65536) for _ in range(WORDS)]
    changed = words.copy()
    for position in range(0, WORDS, 40):
        changed[position] ^= 0x39
    reference = _read(1, words)
    target = _read(2, changed)
    identity = PairMapping(word_positions(0, WORDS), {}, 0)
    original = PairMapping(array("i", [UNKNOWN]) * WORDS, {}, 0, True)

    assert (
        bridges._inner_fragments(
            reference, target, identity, original, 0, 0, CancellationToken()
        )
        is None
    )


def test_cancelled_internal_search_stops_before_refinement() -> None:
    bridge, target, identity, original = _fixture()
    cancel = CancellationToken()
    cancel.cancel()

    with pytest.raises(JobCancelled):
        bridges._extend_pair(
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


@pytest.mark.parametrize("reverse", [False, True])
def test_virtual_drive_recovers_internal_fragments_within_original_budget(
    reverse: bool,
) -> None:
    expected = random.Random(657213).randbytes(20 * 2352)
    order = [0, 7, 14, *range(1, 7), *range(8, 14), 15]
    if reverse:
        order.reverse()
    faults = []
    for call, index in enumerate(order, 1):
        if index < 7:
            words = (1250, 2000)
        elif index < 14:
            words = (2500 + index * 8,)
        else:
            words = tuple(
                word
                for word in range(900, 1800, 4)
                if not (1201 <= word < 1236 or 1300 <= word < 1335)
            )
        faults.append(
            ReadFault(
                call=call,
                kind=FaultKind.CORRUPT,
                corrupt_frames=tuple(5 * 588 + word // 2 for word in words),
                disc_relative=True,
            )
        )

    layout = DiscLayout(
        "internal-fragments",
        (DiscTrack(1, SectorAddress(0), SectorAddress(20)),),
        SectorAddress(20),
    )
    drive = VirtualDrive(layout, MemoryPcm(expected), faults=tuple(faults))
    available = SampleRange(SampleFramePosition(0), SampleFramePosition(20 * 588))
    with drive.open(layout.media_id) as session:
        reader = SecureReader(
            session, drive.info, available, SecureSettings(RecoveryQuality.LOW)
        )
        result = reader.read(SectorAddress(5), SectorCount(4), CancellationToken())

    assert result.pcm == expected[5 * 2352 : 9 * 2352]
    assert reader.report.attempts == reader.report.independent_reads == 16
    assert reader.report.reconstructed_frames == 2352
    assert not reader.report.unresolved_ranges
