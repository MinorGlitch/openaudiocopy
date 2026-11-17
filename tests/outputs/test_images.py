"""Exact image PCM, unchanged track verification and whole-file publication."""

import hashlib
import json
import struct
import wave
from dataclasses import replace
from pathlib import Path

import pytest
from recovery.jobs import start_job

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, JobProgress, TrackStatus
from openaudiocopy.core.models.audio import GapPolicy, MissingSamples
from openaudiocopy.core.models.disc import DiscLayout, DiscSession, DiscTrack
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.recovery import ReadMode
from openaudiocopy.core.models.units import (
    SampleFrameOffset,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.core.verification.accuraterip.disc import disc_id
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive

from .helpers import image_drive, parse_cue


def reference_ar(
    start: int, end: int, correction: int, *, first: bool, last: bool
) -> tuple[int, int]:
    frames = (end - start) * 588
    begin = 2939 if first else 0
    finish = frames - 2940 if last else frames
    products = [
        (position + 1) * (start * 588 + position + correction + 1)
        for position in range(begin, finish)
    ]
    return sum(products) & 0xFFFFFFFF, sum(
        (value & 0xFFFFFFFF) + (value >> 32) for value in products
    ) & 0xFFFFFFFF


@pytest.mark.parametrize("mode", [ReadMode.SEQUENTIAL, ReadMode.SECURE])
@pytest.mark.parametrize("offset", [-7, 0, 9])
@pytest.mark.parametrize("block", [1, 7, 32])
def test_image_preserves_exact_pcm_cue_positions_and_track_verification(
    tmp_path: Path, mode: ReadMode, offset: int, block: int
) -> None:
    drive = image_drive()
    identity = disc_id(drive.layout)
    expected_ar = (
        reference_ar(3, 15, offset, first=True, last=False),
        reference_ar(15, 28, offset, first=False, last=True),
    )
    database = tmp_path / "response.bin"
    # Separate database records hold the independently calculated v1/v2 values.
    database.write_bytes(
        b"".join(
            struct.pack("<BIII", 2, identity.id1, identity.id2, identity.cddb)
            + b"".join(
                struct.pack("<BII", 8, checksums[version], 0)
                for checksums in expected_ar
            )
            for version in range(2)
        )
    )
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {1: "One", 2: "Two"},
        tmp_path,
        ExtractionSettings(
            read_sectors=SectorCount(block),
            read_offset_frames=SampleFrameOffset(offset),
            read_mode=mode,
            missing_samples=MissingSamples.PAD_SILENCE,
        ),
        output_mode=OutputMode.IMAGE,
        accuraterip_file=database,
    )
    events: list[JobProgress] = []
    result = start_job(plan, drive, CancellationToken(), events.append)
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert len(result.outputs) == len(result.cue_sheets) == 1
    expected = b"".join(
        struct.pack("<I", position + offset + 1)
        if 0 <= position + offset < 28 * 588
        else bytes(4)
        for position in range(28 * 588)
    )
    file = result.outputs[0]
    with wave.open(str(file.path), "rb") as audio:
        assert audio.getnframes() == 28 * 588
        assert audio.readframes(audio.getnframes()) == expected
    assert file.digest.sha256 == hashlib.sha256(expected).hexdigest()
    assert [track.file_range for track in result.tracks] == [
        span.file_range for span in plan.output.files[0].spans
    ]
    assert all(
        track.output == file.path and track.output_checked for track in result.tracks
    )
    assert [track.digest.frames for track in result.tracks if track.digest] == [
        13 * 588,
        15 * 588,
    ]
    assert all(
        track.accuraterip.status == VerificationStatus.VERIFIED
        for track in result.tracks
    )
    for track, expected_checksums in zip(result.tracks, expected_ar, strict=True):
        assert {
            match.version: match.checksum for match in track.accuraterip.matches
        } == dict(enumerate(expected_checksums, 1))
    assert parse_cue(result.cue_sheets[0].read_text()) == [
        (1, 0, file.path.name, 0),
        (1, 1, file.path.name, 3),
        (1, 2, file.path.name, 8),
        (2, 0, file.path.name, 13),
        (2, 1, file.path.name, 15),
        (2, 2, file.path.name, 20),
    ]
    assert [event.work_done for event in events] == sorted(
        event.work_done for event in events
    )
    assert events[-1].work_done == events[-1].work_total
    assert result.directory is not None and not (result.directory / ".work").exists()
    manifest = json.loads((result.directory / "job.json").read_text())
    assert manifest["plan"]["output"]["files"][0]["spans"][1]["file_start"] == 13 * 588


@pytest.mark.parametrize(
    "phase", [JobPhase.READING, JobPhase.WRITING, JobPhase.CHECKING]
)
def test_cancelled_image_never_publishes_partial_audio_or_cue(
    tmp_path: Path, phase: JobPhase
) -> None:
    drive = image_drive()
    plan = make_plan(
        drive.info, drive.layout, [1, 2], {}, tmp_path, output_mode=OutputMode.IMAGE
    )
    token = CancellationToken()

    def stop(event: JobProgress) -> None:
        if (
            event.phase == phase
            and event.track_done > 0
            and (phase != JobPhase.READING or event.track_number == 2)
        ):
            token.cancel()

    result = start_job(plan, drive, token, stop)
    assert result.phase == JobPhase.CANCELLED
    assert all(track.status == TrackStatus.CANCELLED for track in result.tracks)
    assert not result.outputs and not result.cue_sheets
    assert not list(tmp_path.rglob("*.wav")) and not list(tmp_path.rglob("*.cue"))
    assert result.saved_audio is not None
    assert list(tmp_path.rglob("*.pcm")) == [result.saved_audio.path]


def test_multiple_sessions_remain_separate_images_without_hole_pcm(
    tmp_path: Path,
) -> None:
    layout = DiscLayout(
        "sessions",
        (
            DiscTrack(1, SectorAddress(0), SectorAddress(4)),
            DiscTrack(2, SectorAddress(12), SectorAddress(16)),
        ),
        SectorAddress(16),
        (
            DiscSession(1, 1, 1, SectorAddress(4)),
            DiscSession(2, 2, 2, SectorAddress(16)),
        ),
    )
    source = b"".join(struct.pack("<I", frame + 1) for frame in range(16 * 588))
    drive = VirtualDrive(layout, MemoryPcm(source))
    plan = make_plan(
        drive.info, layout, [1, 2], {}, tmp_path, output_mode=OutputMode.IMAGE
    )
    result = start_job(plan, drive, CancellationToken())
    assert result.phase == JobPhase.COMPLETED
    assert len(result.outputs) == len(result.cue_sheets) == 2
    for output, start in zip(result.outputs, (0, 12), strict=True):
        with wave.open(str(output.path), "rb") as audio:
            assert (
                audio.readframes(audio.getnframes())
                == source[start * 2352 : (start + 4) * 2352]
            )
    assert all(
        track.accuraterip.status == VerificationStatus.UNAVAILABLE
        for track in result.tracks
    )


def test_image_requires_discovered_layout_and_includes_all_audio(
    tmp_path: Path,
) -> None:
    drive = image_drive()
    with pytest.raises(ValueError, match="every audio"):
        make_plan(
            drive.info, drive.layout, [1], {}, tmp_path, output_mode=OutputMode.IMAGE
        )
    layout = replace(
        drive.layout,
        tracks=(
            replace(drive.layout.tracks[0], indices_complete=False),
            drive.layout.tracks[1],
        ),
    )
    with pytest.raises(ValueError, match="discovery"):
        make_plan(
            drive.info, layout, [1, 2], {}, tmp_path, output_mode=OutputMode.IMAGE
        )


def test_track_files_still_use_selected_gap_policy(tmp_path: Path) -> None:
    drive = image_drive()
    for policy, frames in [
        (GapPolicy.PREVIOUS, (12, 13)),
        (GapPolicy.NEXT, (13, 15)),
        (GapPolicy.LEAVE_OUT, (10, 13)),
    ]:
        plan = make_plan(
            drive.info,
            drive.layout,
            [1, 2],
            {},
            tmp_path,
            ExtractionSettings(gap_policy=policy),
            create_cue=True,
        )
        result = start_job(plan, drive, CancellationToken())
        assert result.phase == JobPhase.COMPLETED
        assert len(result.outputs) == 2 and len(result.cue_sheets) == 1
        assert tuple(output.digest.frames for output in result.outputs) == tuple(
            sectors * 588 for sectors in frames
        )
