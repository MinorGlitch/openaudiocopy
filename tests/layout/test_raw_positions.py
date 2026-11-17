"""Addressed packets must pass placement checks before entering the Q cache."""

from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError
from openaudiocopy.core.layout.calibration import calibrate
from openaudiocopy.core.layout.detection import detect_layout
from openaudiocopy.core.layout.interfaces import DiscoveryPolicy, InconclusiveLayout
from openaudiocopy.core.layout.raw_positions import decode_window
from openaudiocopy.core.layout.retrieval import Retrieval
from openaudiocopy.core.layout.settings import GapAccuracy, GapMethod, GapSettings
from openaudiocopy.core.layout.subchannel import decode_position, extract_q
from openaudiocopy.core.models.units import SectorAddress

from .fakes import position_q, raw_packet
from .test_methods import MethodDisc


def flip_q(raw: bytes, *bits: int) -> bytes:
    changed = bytearray(raw)
    for bit in bits:
        changed[bit] ^= 0x40
    return bytes(changed)


def window(disc: MethodDisc, *, damaged: dict[int, bytes]) -> bytes:
    return b"".join(damaged.get(at, disc.packet(at)) for at in range(93, 97))


@pytest.mark.parametrize("delay", (0, 3))
def test_stale_neighbour_does_not_conflict_with_later_addressed_read(
    delay: int,
) -> None:
    disc = MethodDisc()
    disc.raw_delay = delay
    reader = Retrieval(disc, GapMethod.A, CancellationToken(), DiscoveryPolicy())
    calibrate(reader)
    visits = 0

    def stale(coordinate: int, packet: bytes) -> bytes:
        nonlocal visits
        if coordinate == 90:
            visits += 1
            if visits == 1:
                return disc.packet(82 - delay)
        return packet

    disc.filter = stale
    assert reader.read(82 - delay, fresh=False).absolute == 82 - delay
    assert reader.read(90 - delay, fresh=False).absolute == 90 - delay
    assert visits >= 2


def test_persistently_stale_target_is_unknown_not_relabelled() -> None:
    disc = MethodDisc()
    reader = Retrieval(disc, GapMethod.A, CancellationToken(), DiscoveryPolicy())
    calibrate(reader)
    disc.filter = lambda at, raw: disc.packet(82) if at == 90 else raw
    with pytest.raises(InconclusiveLayout):
        reader.read(90, fresh=False)


def test_genuine_same_address_conflict_still_fails() -> None:
    disc = MethodDisc()
    reader = Retrieval(disc, GapMethod.A, CancellationToken(), DiscoveryPolicy())
    calibrate(reader)
    reader.read(82, fresh=False)
    disc.filter = lambda at, raw: position_q(90, 1, 2, 87) if at == 90 else raw
    with pytest.raises(DeviceError, match="Conflicting"):
        reader.read(100, fresh=False)


@pytest.mark.parametrize("accuracy", tuple(GapAccuracy))
@pytest.mark.parametrize("delay", (0, 3))
def test_original_crc_and_timing_recover_damaged_program_address(
    accuracy: GapAccuracy, delay: int
) -> None:
    disc = MethodDisc()
    disc.raw_delay = delay
    visits = 0

    def damage(at: int, raw: bytes) -> bytes:
        nonlocal visits
        if at == 94 + delay:
            visits += 1
            return flip_q(raw, 79)
        return raw

    disc.filter = damage
    result = detect_layout(
        disc,
        CancellationToken(),
        settings=GapSettings(GapMethod.A, accuracy),
        include_indices=False,
    )
    assert result.layout.gaps_known, result.issues
    assert result.layout.tracks[1].pregap_start == 95
    assert visits >= 2


def test_strict_decoding_and_calibration_never_repair_addresses() -> None:
    disc = MethodDisc()
    damaged = flip_q(disc.packet(94), 79)
    with pytest.raises(ValueError, match="CRC"):
        decode_position(damaged)
    positions, corrected = decode_window(
        window(disc, damaged={94: damaged}), 93, disc.layout, None
    )
    assert 94 not in positions
    assert not corrected


@pytest.mark.parametrize("bit", range(96))
def test_only_absolute_address_bits_are_recoverable(bit: int) -> None:
    disc = MethodDisc()
    original = disc.packet(94)
    damaged = flip_q(original, bit)
    positions, corrected = decode_window(
        window(disc, damaged={94: damaged}), 93, disc.layout, 0
    )
    assert 94 not in positions
    if 56 <= bit < 80:
        assert corrected[94].position == decode_position(original)
        assert corrected[94].original == extract_q(damaged)
    else:
        assert not corrected


def test_correction_needs_unchanged_neighbours_in_the_same_read() -> None:
    disc = MethodDisc()
    damaged = {94: flip_q(disc.packet(94), 79), 93: flip_q(disc.packet(93), 79)}
    _, corrected = decode_window(window(disc, damaged=damaged), 93, disc.layout, 0)
    assert not corrected


def test_two_bit_damage_is_not_corrected() -> None:
    disc = MethodDisc()
    damaged = flip_q(disc.packet(94), 78, 79)
    _, corrected = decode_window(
        window(disc, damaged={94: damaged}), 93, disc.layout, 0
    )
    assert not corrected


def test_valid_crc_for_another_sector_is_never_corrected() -> None:
    disc = MethodDisc()
    stale = disc.packet(93)
    positions, corrected = decode_window(
        window(disc, damaged={94: stale}), 93, disc.layout, 0
    )
    assert 94 not in positions
    assert not corrected


def test_crc_alone_cannot_override_inconsistent_track_relative_time() -> None:
    disc = MethodDisc()
    wrong_time = position_q(94, 1, 3, 90)
    damaged = flip_q(wrong_time, 79)
    _, corrected = decode_window(
        window(disc, damaged={94: damaged}), 93, disc.layout, 0
    )
    assert not corrected


def test_index_zero_countdown_does_not_supply_a_repair_address() -> None:
    disc = MethodDisc()
    damaged = flip_q(disc.packet(95), 79)
    _, corrected = decode_window(
        window(disc, damaged={95: damaged}), 93, disc.layout, 0
    )
    assert not corrected


def test_correction_requires_repeated_reads_even_at_lowest_accuracy() -> None:
    disc = MethodDisc()
    reader = Retrieval(
        disc,
        GapMethod.A,
        CancellationToken(),
        GapSettings(accuracy=GapAccuracy.INACCURATE).policy(),
    )
    calibrate(reader)
    calls = 0

    def damage(at: int, raw: bytes) -> bytes:
        nonlocal calls
        if at == 94:
            calls += 1
            return flip_q(raw, 79) if calls == 1 else bytes(96)
        return raw

    disc.filter = damage
    with pytest.raises(InconclusiveLayout):
        reader.read(94, fresh=True)
    assert calls == 2


def test_correction_rejects_a_later_valid_conflicting_index() -> None:
    disc = MethodDisc()
    reader = Retrieval(disc, GapMethod.A, CancellationToken(), DiscoveryPolicy())
    calibrate(reader)
    calls = 0

    def damage(at: int, raw: bytes) -> bytes:
        nonlocal calls
        if at == 94:
            calls += 1
            if calls == 1:
                return flip_q(raw, 79)
            return position_q(94, 1, 2, 91)
        return raw

    disc.filter = damage
    with pytest.raises(DeviceError, match="Conflicting"):
        reader.read(94, fresh=True)


def test_correction_accepts_an_unchanged_reread_of_the_same_position() -> None:
    disc = MethodDisc()
    reader = Retrieval(disc, GapMethod.A, CancellationToken(), DiscoveryPolicy())
    calibrate(reader)
    calls = 0

    def damage(at: int, raw: bytes) -> bytes:
        nonlocal calls
        if at == 94:
            calls += 1
            if calls == 1:
                return flip_q(raw, 79)
        return raw

    disc.filter = damage
    assert reader.read(94, fresh=True) == decode_position(disc.packet(94))
    assert calls == 2


def test_address_correction_preserves_flags() -> None:
    disc = MethodDisc()
    packet = bytearray(extract_q(disc.packet(94)))
    packet[0] |= 0x10
    emphasized = raw_packet(bytes(packet[:10]))
    _, corrected = decode_window(
        window(disc, damaged={94: flip_q(emphasized, 79)}), 93, disc.layout, 0
    )
    original = decode_position(disc.packet(94))
    assert original is not None
    assert corrected[94].position == replace(original, pre_emphasis=True)


@pytest.mark.parametrize("accuracy", (GapAccuracy.ACCURATE, GapAccuracy.SECURE))
def test_calibration_retries_a_window_with_transient_stale_positions(
    accuracy: GapAccuracy,
) -> None:
    disc = MethodDisc()
    starts = {max(0, t.start - 12) for t in disc.layout.tracks}
    seen: set[int] = set()

    def stale(at: int, raw: bytes) -> bytes:
        if at in starts and at not in seen:
            seen.add(at)
            return disc.packet(at + 1)
        return raw

    disc.filter = stale
    result = detect_layout(
        disc, CancellationToken(), settings=GapSettings(GapMethod.A, accuracy)
    )
    assert result.layout == disc.truth, result.issues


def test_calibration_does_not_admit_persistently_inconsistent_windows() -> None:
    disc = MethodDisc()
    starts = {max(0, t.start - 12) for t in disc.layout.tracks}
    disc.filter = lambda at, raw: disc.packet(at + 1) if at in starts else raw
    result = detect_layout(disc, CancellationToken(), settings=GapSettings(GapMethod.A))
    assert not result.layout.gaps_known
    assert result.issues
    assert len(disc.calls) == len(starts) * DiscoveryPolicy().attempts_per_sector


def test_stale_countdown_cannot_block_single_track_calibration() -> None:
    disc = MethodDisc()
    disc.truth = replace(
        disc.truth,
        tracks=disc.truth.tracks[:1],
        lead_out=SectorAddress(100),
        sessions=(),
    )
    disc.layout = replace(
        disc.layout,
        tracks=disc.layout.tracks[:1],
        lead_out=SectorAddress(100),
        sessions=(),
    )
    visits = 0

    def stale(at: int, raw: bytes) -> bytes:
        nonlocal visits
        if at == 0:
            visits += 1
            if visits == 1:
                return disc.packet(1)
        return raw

    disc.filter = stale
    result = detect_layout(disc, CancellationToken(), settings=GapSettings(GapMethod.A))
    assert result.layout == disc.truth, result.issues


def test_correction_confirmation_counts_against_query_budget() -> None:
    disc = MethodDisc()
    reader = Retrieval(disc, GapMethod.A, CancellationToken(), DiscoveryPolicy())
    calibrate(reader)
    disc.filter = lambda at, raw: flip_q(raw, 79) if at == 94 else raw
    reader.policy = replace(reader.policy, max_queries=reader.queries + 1)
    with pytest.raises(InconclusiveLayout, match="work limit"):
        reader.read(94, fresh=True)


def test_cancelling_address_confirmation_prevents_acceptance() -> None:
    from openaudiocopy.core.control import JobCancelled

    disc = MethodDisc()
    cancel = CancellationToken()
    reader = Retrieval(disc, GapMethod.A, cancel, DiscoveryPolicy())
    calibrate(reader)
    visits = 0

    def damage(at: int, raw: bytes) -> bytes:
        nonlocal visits
        if at == 94:
            visits += 1
            if visits == 2:
                cancel.cancel()
            return flip_q(raw, 79)
        return raw

    disc.filter = damage
    with pytest.raises(JobCancelled):
        reader.read(94, fresh=True)
