"""Independent selection geometry and failure-log regressions from review."""

import wave
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, TrackIndex
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.recovery import ReadMode, RecoveryQuality, SecureSettings
from openaudiocopy.core.models.units import (
    SampleFrameOffset,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
)
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import FaultKind, MemoryPcm, ReadFault, VirtualDrive
from openaudiocopy.outputs.logfile import read_report


def test_range_inside_next_pregap_uses_resolved_toc_ownership(tmp_path: Path) -> None:
    # The complete program is readable: the explicit INDEX00 joins two extents.
    layout = DiscLayout(
        media_id="touching-audio-extents",
        tracks=(
            DiscTrack(1, SectorAddress(0), SectorAddress(4)),
            DiscTrack(
                2,
                SectorAddress(6),
                SectorAddress(10),
                indices=(TrackIndex(0, SectorAddress(4)),),
            ),
        ),
        lead_out=SectorAddress(10),
    )
    pcm = bytes.fromhex("0100ffff") * (10 * 588)
    drive = VirtualDrive(layout, MemoryPcm(pcm))
    assert layout.audio_regions() == ((0, 10),)
    plan = make_plan(
        drive.info,
        layout,
        [],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False),
        output_mode=OutputMode.RANGE,
        selection=SampleRange(
            SampleFramePosition(4 * 588), SampleFramePosition(6 * 588)
        ),
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert [track.number for track in result.tracks] == [1]
    with wave.open(str(result.outputs[0].path)) as stream:
        assert stream.readframes(stream.getnframes()) == pcm[4 * 2352 : 6 * 2352]


@pytest.mark.parametrize("correction", [0, 47])
def test_failed_index_log_preserves_and_bounds_suspicious_positions(
    tmp_path: Path, correction: int
) -> None:
    layout = DiscLayout(
        media_id="failed-index-gap",
        tracks=(
            DiscTrack(
                number=1,
                start=SectorAddress(3),
                end=SectorAddress(12),
                indices=(TrackIndex(0, SectorAddress(0)),),
            ),
        ),
        lead_out=SectorAddress(12),
    )
    drive = VirtualDrive(
        layout,
        MemoryPcm(bytes.fromhex("0100ffff") * (12 * 588)),
        faults=tuple(ReadFault(i, FaultKind.READ_ERROR) for i in range(1, 17)),
    )
    plan = make_plan(
        drive.info,
        layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(
            use_accuraterip=False,
            read_offset_frames=SampleFrameOffset(correction),
            read_mode=ReadMode.SECURE,
            secure=SecureSettings(quality=RecoveryQuality.LOW),
        ),
        output_mode=OutputMode.INDICES,
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.phase == JobPhase.FAILED
    assert result.tracks[0].recovery.unresolved_ranges
    assert result.log_path is not None
    log = read_report(result.log_path)
    gap = log.split("Track  1, Index  0", 1)[1].split("Track  1, Index  1", 1)[0]
    program = log.split("Track  1, Index  1", 1)[1]
    assert "Suspicious position" in gap
    assert "Suspicious position" not in program
