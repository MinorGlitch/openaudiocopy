"""Exact image PCM, unchanged track verification and whole-file publication."""

import hashlib
import struct
import wave
from dataclasses import replace
from pathlib import Path

import pytest
from support.builders import plan_for
from support.extraction_jobs import run_extraction, saved_manifest
from support.grids import all_pairs
from support.outputs import image_drive, parse_cue

from openaudiocopy.application.cue_export import save_cue
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.jobs.model import JobPhase, JobProgress, TrackStatus
from openaudiocopy.core.models.audio import GapPolicy, MissingSamples
from openaudiocopy.core.models.disc import DiscLayout, DiscSession, DiscTrack
from openaudiocopy.core.models.output import CueSheet, OutputMode
from openaudiocopy.core.models.recovery import ReadMode
from openaudiocopy.core.models.units import (
    SampleFrameOffset,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.pcm.checksums import PcmDigest
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.core.verification.accuraterip.disc import disc_id
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive
from openaudiocopy.outputs.report import result_text
from openaudiocopy.outputs.wave import Progress, write_wave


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


@pytest.mark.parametrize(
    ("mode", "offset", "block"),
    all_pairs(
        [ReadMode.SEQUENTIAL, ReadMode.SECURE],
        [-7, 0, 9],
        [1, 7, 32],
    ),
)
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
    result = run_extraction(plan, drive, CancellationToken(), events.append)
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
    assert result.directory is not None and not list(result.directory.glob(".work*"))
    manifest = saved_manifest(result)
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

    result = run_extraction(plan, drive, token, stop)
    assert result.phase == JobPhase.CANCELLED
    assert all(track.status == TrackStatus.CANCELLED for track in result.tracks)
    assert not result.outputs and not result.cue_sheets
    assert not list(tmp_path.rglob("*.wav")) and not list(tmp_path.rglob("*.cue"))
    assert not list(tmp_path.rglob("*.pcm"))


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
    result = run_extraction(plan, drive, CancellationToken())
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
        destination = tmp_path / policy.name
        destination.mkdir()
        plan = make_plan(
            drive.info,
            drive.layout,
            [1, 2],
            {},
            destination,
            ExtractionSettings(gap_policy=policy),
            create_cue=True,
        )
        result = run_extraction(plan, drive, CancellationToken())
        assert result.phase == JobPhase.COMPLETED
        assert len(result.outputs) == 2 and len(result.cue_sheets) == 1
        assert tuple(output.digest.frames for output in result.outputs) == tuple(
            sectors * 588 for sectors in frames
        )


def _session_drive() -> VirtualDrive:
    layout = DiscLayout(
        media_id="verifier-separated-sessions",
        tracks=(
            DiscTrack(1, SectorAddress(0), SectorAddress(4)),
            DiscTrack(2, SectorAddress(12), SectorAddress(16)),
        ),
        lead_out=SectorAddress(16),
        sessions=(
            DiscSession(1, 1, 1, SectorAddress(4)),
            DiscSession(2, 2, 2, SectorAddress(16)),
        ),
    )
    pcm = b"".join(struct.pack("<I", frame + 1) for frame in range(16 * 588))
    return VirtualDrive(layout, MemoryPcm(pcm))


def _pcm(path: Path) -> bytes:
    with wave.open(str(path), "rb") as source:
        return source.readframes(source.getnframes())


@pytest.mark.parametrize(
    "phase", (JobPhase.READING, JobPhase.WRITING, JobPhase.CHECKING)
)
def test_later_image_cancel_preserves_only_the_first_complete_pair(
    tmp_path: Path, phase: JobPhase
) -> None:
    drive = _session_drive()
    plan = make_plan(
        drive.info, drive.layout, [1, 2], {}, tmp_path, output_mode=OutputMode.IMAGE
    )
    token = CancellationToken()

    def cancel_second(event: JobProgress) -> None:
        if event.phase == phase and event.track_number == 2:
            token.cancel()

    result = run_extraction(plan, drive, token, cancel_second)
    assert result.phase == JobPhase.CANCELLED
    assert [track.status for track in result.tracks] == [
        TrackStatus.WRITTEN,
        TrackStatus.CANCELLED,
    ]
    assert len(result.outputs) == len(result.cue_sheets) == 1
    assert result.outputs[0].track_numbers == (1,)
    assert result.tracks[0].output == result.outputs[0].path
    assert result.tracks[0].output_checked
    assert result.tracks[1].output is None
    assert not result.tracks[1].output_checked
    assert result.outputs[0].path.is_file() and result.cue_sheets[0].is_file()
    assert tuple(plan.output_directory.rglob("*.wav")) == (result.outputs[0].path,)
    assert tuple(plan.output_directory.rglob("*.cue")) == result.cue_sheets
    assert not tuple(plan.output_directory.rglob("*.pcm"))
    assert not list(tmp_path.rglob("*.pcm"))
    assert all(
        path.samefile(result.outputs[0].path) for path in tmp_path.rglob("*.wav")
    )

    assert result.directory is not None
    manifest = saved_manifest(result)
    assert len(manifest["result"]["outputs"]) == 1
    assert manifest["result"]["tracks"][1]["output"] is None
    report = result_text(result)
    assert result.outputs[0].path.relative_to(result.directory).as_posix() in report
    # EAC retains the planned filename on an aborted range; it does not assert
    # publication. Only the first image receives Copy OK.
    assert plan.output.files[1].filename in report
    assert report.count("Copy OK") == 1
    assert "Copy aborted" in report
    assert report.count("     Copy OK") == 1
    assert "Extraction cancelled" in report


def test_corrupted_later_image_fails_reread_and_retains_prior_complete_pair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drive = _session_drive()
    plan = make_plan(
        drive.info, drive.layout, [1, 2], {}, tmp_path, output_mode=OutputMode.IMAGE
    )
    damaged_name = plan.output.files[1].filename

    def corrupt_written_audio(
        spool: Path,
        destination: Path,
        expected: PcmDigest,
        cancel: CancellationToken,
        progress: Progress,
    ) -> None:
        write_wave(spool, destination, expected, cancel, progress)
        if destination.name == damaged_name:
            content = bytearray(destination.read_bytes())
            content[-5] ^= 1
            destination.write_bytes(content)

    monkeypatch.setattr("openaudiocopy.outputs.audio.write_wave", corrupt_written_audio)
    result = run_extraction(plan, drive, CancellationToken())
    # The failed file is reported in its item; the run itself completes.
    assert result.phase == JobPhase.COMPLETED
    assert result.failure is None
    assert [error.path.name for error in result.output_errors] == [damaged_name]
    assert "     File write error\n" in result_text(result)
    assert [track.status for track in result.tracks] == [
        TrackStatus.WRITTEN,
        TrackStatus.FAILED,
    ]
    assert len(result.outputs) == len(result.cue_sheets) == 1
    assert result.tracks[1].digest is not None
    assert result.tracks[1].output is None
    assert not result.tracks[1].output_checked
    assert not list(tmp_path.rglob(damaged_name))
    assert not tuple(plan.output_directory.rglob("*.pcm"))
    assert not list(tmp_path.rglob("*.pcm"))


@pytest.mark.parametrize("offset", (-17, 0, 23))
@pytest.mark.parametrize("mode", (ReadMode.SEQUENTIAL, ReadMode.SECURE))
def test_image_is_exact_concatenation_of_same_policy_track_outputs(
    tmp_path: Path, offset: int, mode: ReadMode
) -> None:
    drive = image_drive()
    settings = ExtractionSettings(
        read_offset_frames=SampleFrameOffset(offset),
        gap_policy=GapPolicy.NEXT,
        missing_samples=MissingSamples.PAD_SILENCE,
        read_mode=mode,
    )
    tracks_plan = plan_for(drive, [1, 2], tmp_path, settings)
    image_plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        settings,
        output_mode=OutputMode.IMAGE,
    )
    tracks = run_extraction(tracks_plan, drive, CancellationToken())
    image = run_extraction(image_plan, drive, CancellationToken())
    assert tracks.phase == image.phase == JobPhase.COMPLETED
    joined = b"".join(_pcm(output.path) for output in tracks.outputs)
    assert _pcm(image.outputs[0].path) == joined
    assert image.outputs[0].digest.sha256 == hashlib.sha256(joined).hexdigest()
    for file_track, image_track in zip(tracks.tracks, image.tracks, strict=True):
        assert image_track.digest == file_track.digest
        assert image_track.missing_ranges == file_track.missing_ranges
        assert image_track.accuraterip == file_track.accuraterip
        assert image_track.checksums == tuple(
            replace(checksum, run_id=image_plan.job_id)
            for checksum in file_track.checksums
        )


def test_standalone_saves_each_session_without_audio(tmp_path: Path) -> None:
    drive = _session_drive()
    plan = make_plan(drive.info, drive.layout, [1, 2], {}, tmp_path, create_cue=True)
    assert len(plan.output.cue_sheets) == 2
    for sheet in plan.output.cue_sheets:
        destination = save_cue(sheet, tmp_path / sheet.filename, CancellationToken())
        text = destination.read_text()
        assert f"Audio selection from session {sheet.session_number};" in text
    assert len(list(tmp_path.iterdir())) == 2
    assert not list(tmp_path.glob("*.wav"))


def test_cancelled_cue_replacement_preserves_original(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openaudiocopy.application import cue_export

    drive = image_drive()
    plan = make_plan(drive.info, drive.layout, [1, 2], {}, tmp_path, create_cue=True)
    sheet = plan.output.cue_sheets[0]
    destination = tmp_path / sheet.filename
    destination.write_bytes(b"Original user CUE")
    token = CancellationToken()
    original_write = cue_export.write_cue

    def cancel_write(sheet: CueSheet, path: Path, cancel: CancellationToken) -> None:
        original_write(sheet, path, cancel)
        token.cancel()

    monkeypatch.setattr(cue_export, "write_cue", cancel_write)
    with pytest.raises(JobCancelled):
        save_cue(sheet, destination, token, overwrite=True)
    assert destination.read_bytes() == b"Original user CUE"
    assert not list(tmp_path.glob(".openaudiocopy-cue-*"))
