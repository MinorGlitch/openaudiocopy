"""Discovery expectations come from explicit sector geometry, not its search."""

import random
from dataclasses import replace

import pytest
from support.subchannel import QDisc, catalog_q, example, position_q, raw_packet, track

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.layout.discovery import discover_layout
from openaudiocopy.core.layout.interfaces import DiscoveryPolicy
from openaudiocopy.core.layout.subchannel import decode_position
from openaudiocopy.core.models.disc import (
    DiscLayout,
    DiscSession,
    TrackIndex,
    TrackKind,
)
from openaudiocopy.core.models.units import SectorAddress


def test_raw_position_decoder_uses_q_crc_bcd_and_track_relative_time() -> None:
    position = decode_position(position_q(12345, 12, 3, 4321, data=True))
    assert position is not None
    assert (position.absolute, position.track, position.index, position.relative) == (
        12345,
        12,
        3,
        4321,
    )
    assert position.kind == TrackKind.DATA
    assert decode_position(raw_packet(bytes((2,)) + bytes(9))) is None
    pregap = decode_position(position_q(99, 2, 0, 1))
    assert pregap is not None and pregap.relative == 1


@pytest.mark.parametrize(
    "payload",
    [
        bytes.fromhex("01 1a 01 00 00 00 00 00 02 00"),
        bytes.fromhex("01 01 01 00 60 00 00 00 02 00"),
        bytes.fromhex("01 01 01 00 00 00 01 00 02 00"),
    ],
)
def test_invalid_crc_valid_position_fields_are_rejected(payload: bytes) -> None:
    with pytest.raises(ValueError):
        decode_position(raw_packet(payload))


def test_complete_gap_and_higher_index_discovery_preserves_toc_identity() -> None:
    source = QDisc(example())
    progress = []
    result = discover_layout(source, CancellationToken(), progress.append)
    assert result.complete
    assert result.issues == ()
    assert result.layout == source.truth
    assert result.layout.toc_hash == source.layout.toc_hash
    assert len(source.requests) < 100
    assert progress[-1].queries == len(source.requests)


def test_gap_only_scan_does_not_search_or_claim_higher_indices() -> None:
    source = QDisc(example())
    progress = []
    gaps = discover_layout(
        source, CancellationToken(), progress.append, include_indices=False
    )
    assert gaps.layout.gaps_known
    assert [t.pregap_start for t in gaps.layout.tracks] == [0, 95]
    assert not any(t.indices_complete for t in gaps.layout.tracks)
    assert all(i.number <= 1 for t in gaps.layout.tracks for i in t.indices)
    assert {p.stage for p in progress} == {"Pregap"}
    assert all(p.index_number is None for p in progress)

    source.layout = gaps.layout
    source.requests.clear()
    progress.clear()
    result = discover_layout(source, CancellationToken(), progress.append)
    assert result.layout == source.truth
    assert {p.stage for p in progress} == {"Indices"}
    assert {p.index_number for p in progress} == {1, 2, 3}


@pytest.mark.parametrize("fault", ["crc", "address", "timing", "catalog", "read"])
def test_one_unusable_sector_on_a_boundary_places_it_within_a_sector(
    fault: str,
) -> None:
    source = QDisc(example())

    def damage(address: int, packet: bytes) -> bytes:
        if address != 95:
            return packet
        if fault == "read":
            raise DeviceError(DeviceErrorCode.READ_FAILED, "bad sector")
        if fault == "address":
            return position_q(94, 1, 3, 91)
        if fault == "timing":
            return position_q(95, 2, 0, 0)
        if fault == "catalog":
            return catalog_q(95, isrc=True)
        broken = bytearray(packet)
        broken[95] ^= 0x40
        return bytes(broken)

    source.filter = damage
    result = discover_layout(source, CancellationToken())

    # Sector 94 is still track 1 and sector 96 already the pregap, so the
    # pregap begins at sector 95 or 96. Sector 95 is counted to track 1.
    assert result.complete
    assert result.layout.tracks[0] == source.truth.tracks[0]
    assert result.layout.tracks[1].indices == (
        TrackIndex(0, SectorAddress(96), approximate=True),
        TrackIndex(1, SectorAddress(100)),
        TrackIndex(2, SectorAddress(140)),
    )
    assert not result.issues


def test_transient_invalid_q_then_valid_packet_can_be_used() -> None:
    source = QDisc(example())
    visits: dict[int, int] = {}

    def transient(address: int, packet: bytes) -> bytes:
        visits[address] = visits.get(address, 0) + 1
        return bytes(96) if visits[address] == 1 else packet

    source.filter = transient
    result = discover_layout(source, CancellationToken())
    assert result.layout == source.truth


def test_conflicting_repeated_boundary_discards_staged_geometry() -> None:
    source = QDisc(example())
    visits = 0

    def conflict(address: int, packet: bytes) -> bytes:
        nonlocal visits
        if address == 95:
            visits += 1
            if visits > 1:
                return position_q(95, 1, 3, 92)
        return packet

    source.filter = conflict
    with pytest.raises(DeviceError, match="Conflicting"):
        discover_layout(source, CancellationToken())
    assert not source.layout.gaps_known


@pytest.mark.parametrize(
    "code",
    [
        DeviceErrorCode.MEDIA_CHANGED,
        DeviceErrorCode.DISCONNECTED,
        DeviceErrorCode.UNSUPPORTED,
        DeviceErrorCode.INVALID_RESPONSE,
    ],
)
def test_device_failures_propagate_without_a_partial_result(
    code: DeviceErrorCode,
) -> None:
    source = QDisc(example())

    def fail(address: int, packet: bytes) -> bytes:
        raise DeviceError(code, "stop")

    source.filter = fail
    with pytest.raises(DeviceError) as caught:
        discover_layout(source, CancellationToken())
    assert caught.value.code == code


def test_discovery_cancellation_and_work_limits_are_bounded() -> None:
    source = QDisc(example())
    token = CancellationToken()

    def stop(address: int, packet: bytes) -> bytes:
        token.cancel()
        return packet

    source.filter = stop
    with pytest.raises(JobCancelled):
        discover_layout(source, token)
    assert len(source.requests) == 1

    source = QDisc(example())
    result = discover_layout(
        source, CancellationToken(), policy=DiscoveryPolicy(max_queries=2)
    )
    assert not result.complete
    assert len(source.requests) == 2
    assert any("work limit" in issue.message for issue in result.issues)


def test_multisession_scan_never_reads_the_hole_or_guesses_later_first_pregap() -> None:
    truth = DiscLayout(
        "multi",
        (
            track(1, 0, 10, (1, 0), (2, 6)),
            track(2, 11500, 11600, (1, 11500), data=True),
        ),
        SectorAddress(11600),
        (
            DiscSession(1, 1, 1, SectorAddress(10)),
            DiscSession(2, 2, 2, SectorAddress(11600)),
        ),
    )
    source = QDisc(truth)
    result = discover_layout(source, CancellationToken())
    assert result.layout.tracks[0] == truth.tracks[0]
    assert result.layout.tracks[1].indices_complete
    assert not result.layout.tracks[1].pregap_known
    assert all(address < 10 or 11500 <= address < 11600 for address in source.requests)
    assert result.layout.toc_hash == truth.toc_hash


def test_same_session_data_pregap_closes_readable_audio() -> None:
    truth = DiscLayout(
        "mixed",
        (track(1, 0, 100, (1, 0)), track(2, 100, 150, (0, 90), (1, 100), data=True)),
        SectorAddress(150),
    )
    source = QDisc(truth)
    assert source.layout.audio_regions() == ()
    result = discover_layout(source, CancellationToken())
    assert result.complete
    assert result.layout.audio_regions() == ((0, 90),)


def test_known_geometry_requires_no_transport_calls() -> None:
    source = QDisc(example())
    source.layout = source.truth
    assert discover_layout(source, CancellationToken()).layout == source.truth
    assert not source.requests


def test_partial_higher_indices_are_replaced_without_duplicates() -> None:
    source = QDisc(example())
    source.layout = replace(
        source.truth,
        tracks=tuple(replace(t, indices_complete=False) for t in source.truth.tracks),
    )
    result = discover_layout(source, CancellationToken())
    assert result.complete
    assert result.layout == source.truth


def test_deadline_rejects_a_transfer_returning_after_the_budget() -> None:
    source = QDisc(example())
    now = 0.0

    def slow(address: int, packet: bytes) -> bytes:
        nonlocal now
        now += 2.0
        return packet

    source.filter = slow
    result = discover_layout(
        source,
        CancellationToken(),
        policy=DiscoveryPolicy(timeout_seconds=1),
        clock=lambda: now,
    )
    assert len(source.requests) == 1
    assert not result.complete and not result.layout.gaps_known
    assert any("work limit" in issue.message for issue in result.issues)
    assert all(not track.indices_complete for track in result.layout.tracks)


@pytest.mark.parametrize("adr", [2, 3])
def test_catalog_or_isrc_interior_probe_does_not_hide_valid_boundaries(
    adr: int,
) -> None:
    source = QDisc(example())
    source.filter = lambda address, packet: (
        raw_packet(bytes((adr,)) + bytes(9)) if address == 51 else packet
    )

    result = discover_layout(source, CancellationToken())

    assert result.complete
    assert result.layout == source.truth
    assert not result.issues


@pytest.mark.parametrize("seed", range(40))
def test_discovered_geometry_matches_independent_random_transition_table(
    seed: int,
) -> None:
    rng = random.Random(seed)
    starts = [rng.randrange(8)]
    for _ in range(3):
        starts.append(starts[-1] + rng.randrange(50, 500))

    tracks = []
    for number, (start, end) in enumerate(zip(starts, starts[1:], strict=False), 1):
        gap = start if number == 1 else rng.randrange(11)
        indices = [(1, start)]
        if gap:
            indices.insert(0, (0, start - gap))
        positions = sorted(rng.sample(range(start + 1, end - 11), 3))
        numbers = sorted(rng.sample(range(2, 15), 3))
        indices.extend(zip(numbers, positions, strict=True))
        tracks.append(track(number, start, end, *indices))
    truth = DiscLayout("generated-q", tuple(tracks), SectorAddress(starts[-1]))
    source = QDisc(truth)

    result = discover_layout(source, CancellationToken())

    assert result.complete
    assert result.layout == truth
    assert not result.issues
