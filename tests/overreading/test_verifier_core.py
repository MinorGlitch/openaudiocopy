"""Independent edge-policy and secure-stream verifier probes."""

import wave
from dataclasses import replace
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode, ReadBlock
from openaudiocopy.core.extraction.edges import BoundaryReader
from openaudiocopy.core.extraction.samples import read_samples
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.audio import MissingSamples
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.edges import EdgeStatus
from openaudiocopy.core.models.recovery import ReadMode, SecureSettings
from openaudiocopy.core.models.units import (
    SampleFrameOffset,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.hardware import HardwareService

from .helpers import EdgeBackend


@pytest.mark.parametrize("correction", [-589, -588, -587, -1, 1, 587, 588, 589])
@pytest.mark.parametrize("block_sectors", [1, 4])
def test_secure_aligned_edges_match_independent_pcm(
    tmp_path: Path, correction: int, block_sectors: int
) -> None:
    backend = EdgeBackend(correction)
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    drive = drive.with_declared_features(
        SecureSettings(align_reads=False, bypass_cache=True, use_c2=True)
    )
    settings = ExtractionSettings(
        read_sectors=SectorCount(block_sectors),
        read_offset_frames=SampleFrameOffset(correction),
        overread=True,
        use_accuraterip=False,
        read_mode=ReadMode.SECURE,
        secure=SecureSettings(align_reads=False, bypass_cache=True, use_c2=True),
    )
    plan = make_plan(drive.info, drive.layout, [1, 2], {}, tmp_path, settings)
    result = ExtractionJob(plan, drive, token).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    rendered = bytearray()
    for track in result.tracks:
        assert track.output is not None
        with wave.open(str(track.output), "rb") as source:
            rendered.extend(source.readframes(source.getnframes()))
    assert rendered == backend.raw
    assert all(not track.missing_ranges for track in result.tracks)


class ProbeSession:
    def __init__(self) -> None:
        self.layout = DiscLayout(
            "probe",
            (DiscTrack(1, SectorAddress(0), SectorAddress(2)),),
            SectorAddress(2),
        )
        self.calls = []
        self.failures = 0
        self.bad_address = False

    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        cancel.check()
        return ReadBlock("probe", start, bytes(count * 2352))

    def read_edge(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        self.calls.append(start)
        if self.failures:
            self.failures -= 1
            raise DeviceError(DeviceErrorCode.READ_FAILED, "Transient")
        result = self.read(start, count, cancel)
        if self.bad_address:
            return replace(result, start=SectorAddress(start + 1))
        return result


def test_probe_retries_do_not_claim_fresh_audio() -> None:
    source = ProbeSession()
    source.failures = 2
    boundary = BoundaryReader(
        source, SampleRange(SampleFramePosition(0), SampleFramePosition(1176))
    )
    boundary.prepare(
        SampleRange(SampleFramePosition(-47), SampleFramePosition(47)),
        CancellationToken(),
    )
    assert source.calls == [-1, -1, -1]
    assert boundary.observations[0].status == EdgeStatus.READABLE
    block = boundary.read(SectorAddress(-1), SectorCount(1), CancellationToken())
    assert not block.fresh and block.acquisition_id is None


def test_wrong_address_probe_does_not_turn_into_padding() -> None:
    source = ProbeSession()
    source.bad_address = True
    boundary = BoundaryReader(
        source, SampleRange(SampleFramePosition(0), SampleFramePosition(1176))
    )
    with pytest.raises(DeviceError):
        boundary.prepare(
            SampleRange(SampleFramePosition(-47), SampleFramePosition(47)),
            CancellationToken(),
        )
    assert boundary.available.start == 0
    assert source.calls == [-1]


def test_huge_correction_has_bounded_probe_and_exact_padding_count() -> None:
    source = ProbeSession()
    boundary = BoundaryReader(
        source, SampleRange(SampleFramePosition(0), SampleFramePosition(1176))
    )
    requested = SampleRange(SampleFramePosition(-999999), SampleFramePosition(-998823))
    token = CancellationToken()
    boundary.prepare(requested, token)
    assert len(source.calls) == 75
    assert min(source.calls) == -75
    assert boundary.observations[0].status == EdgeStatus.INCONCLUSIVE
    blocks = tuple(
        read_samples(
            boundary,
            requested,
            boundary.available,
            "probe",
            SectorCount(4),
            token,
            missing=MissingSamples.PAD_SILENCE,
        )
    )
    assert sum(block.frames for block in blocks) == 1176
    assert not any(block.observed for block in blocks)
