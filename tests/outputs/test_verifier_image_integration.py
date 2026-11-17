"""Independent image/file integration checks across failure and cancellation."""

import hashlib
import json
import struct
import wave
from dataclasses import replace
from pathlib import Path

import pytest
from recovery.jobs import start_job

from openaudiocopy.application.cue_export import save_cue
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.jobs.model import JobPhase, JobProgress, TrackStatus
from openaudiocopy.core.models.audio import GapPolicy, MissingSamples
from openaudiocopy.core.models.disc import DiscLayout, DiscSession, DiscTrack
from openaudiocopy.core.models.output import CueSheet, OutputMode
from openaudiocopy.core.models.recovery import ReadMode
from openaudiocopy.core.models.units import SampleFrameOffset, SectorAddress
from openaudiocopy.core.pcm.checksums import PcmDigest
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive
from openaudiocopy.outputs.report import result_text
from openaudiocopy.outputs.wave import Progress, write_wave

from .helpers import image_drive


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

    result = start_job(plan, drive, token, cancel_second)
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
    assert result.saved_audio is not None
    assert set(tmp_path.rglob("*.pcm")) == {result.saved_audio.path}
    assert all(
        path.samefile(result.outputs[0].path) for path in tmp_path.rglob("*.wav")
    )

    assert result.directory is not None
    manifest = json.loads((result.directory / "job.json").read_text())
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
    result = start_job(plan, drive, CancellationToken())
    assert result.phase == JobPhase.FAILED
    assert result.failure is not None
    assert result.failure.code == "output_integrity"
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
    assert result.saved_audio is not None
    assert set(tmp_path.rglob("*.pcm")) == {result.saved_audio.path}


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
    tracks_plan = make_plan(drive.info, drive.layout, [1, 2], {}, tmp_path, settings)
    image_plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        settings,
        output_mode=OutputMode.IMAGE,
    )
    tracks = start_job(tracks_plan, drive, CancellationToken())
    image = start_job(image_plan, drive, CancellationToken())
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
        assert f"REM SOURCE_SESSION {sheet.session_number}" in destination.read_text()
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
