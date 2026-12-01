"""Only physical audio edges may extend; missing coverage remains explicit."""

from dataclasses import replace

import pytest
from support.overreading import EdgeBackend

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.extraction.edges import BoundaryReader
from openaudiocopy.core.extraction.samples import read_samples
from openaudiocopy.core.layout.edges import MAX_EDGE_SECTORS, edge_regions
from openaudiocopy.core.models.audio import MissingSamples
from openaudiocopy.core.models.disc import (
    DiscLayout,
    DiscSession,
    DiscTrack,
    TrackIndex,
    TrackKind,
)
from openaudiocopy.core.models.edges import EdgeStatus
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.capabilities import CacheMethod, CacheRule
from openaudiocopy.devices.hardware.session import HardwareSession


def interval(start: int, end: int) -> SampleRange:
    return SampleRange(SampleFramePosition(start), SampleFramePosition(end))


def test_multisession_holes_and_data_are_not_edges() -> None:
    layout = DiscLayout(
        "disc",
        (
            DiscTrack(1, SectorAddress(0), SectorAddress(20)),
            DiscTrack(
                2, SectorAddress(11420), SectorAddress(11500), kind=TrackKind.DATA
            ),
        ),
        SectorAddress(11500),
        (
            DiscSession(1, 1, 1, SectorAddress(20)),
            DiscSession(2, 2, 2, SectorAddress(11500)),
        ),
    )
    assert edge_regions(layout) == ((-75, 20),)
    second_audio = replace(
        layout,
        tracks=(
            replace(layout.tracks[0], kind=TrackKind.DATA),
            replace(layout.tracks[1], kind=TrackKind.AUDIO),
        ),
    )
    assert edge_regions(second_audio) == ((11420, 11575),)


def test_unknown_first_gap_is_not_misidentified_as_lead_in() -> None:
    layout = DiscLayout(
        "disc",
        (DiscTrack(1, SectorAddress(300), SectorAddress(400), pregap_known=False),),
        SectorAddress(400),
    )
    assert edge_regions(layout) == ((300, 475),)
    known_negative = replace(
        layout,
        tracks=(
            replace(
                layout.tracks[0],
                indices=(
                    TrackIndex(0, SectorAddress(-200)),
                    TrackIndex(1, SectorAddress(300)),
                ),
                pregap_known=True,
            ),
        ),
    )
    assert edge_regions(known_negative) == ((-200, 475),)


def test_partial_readable_edge_preserves_observed_samples() -> None:
    backend = EdgeBackend()
    backend.available_edges = (-1, 8)
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    with drive.open(drive.layout.media_id) as session:
        assert isinstance(session, HardwareSession)
        reader = BoundaryReader(session, interval(0, 8 * 588))
        requested = interval(-700, 47)
        reader.prepare(requested, token)
        assert reader.available == interval(-588, 8 * 588)
        observation = reader.observations[0]
        assert observation.status == EdgeStatus.UNSUPPORTED
        assert observation.readable == interval(-588, 0)
        blocks = tuple(
            read_samples(
                reader,
                requested,
                reader.available,
                drive.layout.media_id,
                SectorCount(2),
                token,
                missing=MissingSamples.PAD_SILENCE,
            )
        )
        assert sum(b.frames for b in blocks if not b.observed) == 112
        assert (
            b"".join(b.pcm for b in blocks if b.observed)
            == backend.literal[2352 : (2 * 588 + 47) * 4]
        )


def test_unbounded_correction_never_expands_command_scope() -> None:
    backend = EdgeBackend()
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    with drive.open(drive.layout.media_id) as session:
        assert isinstance(session, HardwareSession)
        with pytest.raises(DeviceError) as caught:
            session.read_edge(
                SectorAddress(-MAX_EDGE_SECTORS - 1), SectorCount(1), token
            )
        assert caught.value.code == DeviceErrorCode.OUT_OF_RANGE
        with pytest.raises(DeviceError):
            session.read(SectorAddress(-1), SectorCount(1), token)
    assert backend.edge_reads == []


def test_cancelled_probe_does_not_expose_audio() -> None:
    backend = EdgeBackend()
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    backend.after_edge = token.cancel
    with drive.open(drive.layout.media_id) as session:
        assert isinstance(session, HardwareSession)
        reader = BoundaryReader(session, interval(0, 8 * 588))
        with pytest.raises(JobCancelled):
            reader.prepare(interval(-47, 47), token)
        assert reader.available.start == 0


def test_displacement_uses_program_audio_and_reaches_the_edge_target() -> None:
    backend = EdgeBackend()
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    connection = backend.connect(backend.info.identifier, token)
    session = HardwareSession(
        connection,
        drive.layout,
        backend.snapshot,
        backend.info,
        CacheRule(CacheMethod.DISPLACE, eviction_sectors=SectorCount(2)),
    )
    backend.transfers.clear()
    block = session.read_edge(
        SectorAddress(-1), SectorCount(1), token, bypass_cache=True
    )
    assert block.fresh and block.acquisition_id is not None
    # Clearing reads both required program sectors before the separate edge
    # command. How many commands that takes is the planner's choice.
    *clearing, target = backend.transfers
    assert target == (-1, 1)
    assert sum(count for _, count in clearing) == 2
    assert all(start >= 0 and start + count <= 8 for start, count in clearing)
    assert backend.edge_reads == [(-1, 1)]
