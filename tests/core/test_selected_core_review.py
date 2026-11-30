"""Independent selection geometry and failure-log regressions from review."""

import wave
from pathlib import Path

import pytest
from core.test_suspicious_extraction import UnreadableSectorsDrive
from extraction_jobs import start_job

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.audio import MissingSamples
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, TrackIndex
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.recovery import (
    ReadMode,
    RecoveryQuality,
    RecoveryStatus,
    SecureSettings,
)
from openaudiocopy.core.models.units import (
    SampleFrameOffset,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive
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
    result = start_job(plan, drive, CancellationToken())
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert [track.number for track in result.tracks] == [1]
    with wave.open(str(result.outputs[0].path)) as stream:
        assert stream.readframes(stream.getnframes()) == pcm[4 * 2352 : 6 * 2352]


@pytest.mark.parametrize("correction", [0, 47])
def test_index_log_bounds_suspicious_positions_to_their_file(
    tmp_path: Path, correction: int
) -> None:
    layout = DiscLayout(
        media_id="unreadable-index-gap",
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
    pcm = bytes.fromhex("0100ffff") * (12 * 588)
    # The first block is the three-sector gap. No command that covers one of
    # its sectors succeeds, whether it reads the block or a single sector.
    gap = range(0, 3)
    drive = UnreadableSectorsDrive(VirtualDrive(layout, MemoryPcm(pcm)), gap)
    plan = make_plan(
        drive.info,
        layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(
            read_sectors=SectorCount(3),
            use_accuraterip=False,
            read_offset_frames=SampleFrameOffset(correction),
            missing_samples=MissingSamples.PAD_SILENCE,
            read_mode=ReadMode.SECURE,
            secure=SecureSettings(quality=RecoveryQuality.LOW),
        ),
        output_mode=OutputMode.INDICES,
    )
    result = start_job(plan, drive, CancellationToken())

    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.tracks[0].recovery.status == RecoveryStatus.SUSPICIOUS
    assert result.tracks[0].recovery.suspicious_ranges == (
        SampleRange(SampleFramePosition(0), SampleFramePosition(3 * 588)),
    )
    # Every readable frame holds the same value. The correction moves the last
    # frames of the gap file into the readable block after the gap.
    gap_file, program_file = (output.path for output in result.outputs)
    with wave.open(str(gap_file)) as stream:
        delivered = stream.readframes(stream.getnframes())
    assert delivered == bytes((3 * 588 - correction) * 4) + pcm[: correction * 4]
    with wave.open(str(program_file)) as stream:
        delivered = stream.readframes(stream.getnframes())
    assert delivered == pcm[: (9 * 588 - correction) * 4] + bytes(correction * 4)

    assert result.log_path is not None
    log = read_report(result.log_path)
    gap = log.split("Track  1, Index  0", 1)[1].split("Track  1, Index  1", 1)[0]
    program = log.split("Track  1, Index  1", 1)[1]
    assert "     Suspicious position 0:00:00" in gap.splitlines()
    assert "Suspicious position" not in program
    assert "There were errors" in log
