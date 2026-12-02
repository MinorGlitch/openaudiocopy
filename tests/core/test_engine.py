"""Independent PCM expectations, device failures and output file ownership."""

import hashlib
import subprocess
import sys
import wave
from dataclasses import replace
from pathlib import Path

import pytest
from support.builders import disc_layout, plan_for
from support.extraction_jobs import run_extraction, saved_manifest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode, ReadBlock
from openaudiocopy.core.jobs.model import (
    TERMINAL_PHASES,
    JobPhase,
    JobProgress,
    LengthError,
    TrackStatus,
)
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.disc import TrackKind
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.core.pcm.checksums import PcmChecksums
from openaudiocopy.core.planning.plan import (
    ExtractionSettings,
    make_plan,
    output_filename,
)
from openaudiocopy.devices.virtual import (
    FaultKind,
    MemoryPcm,
    ReadFault,
    VirtualDrive,
    _VirtualSession,
)
from openaudiocopy.outputs import publication
from openaudiocopy.outputs.logfile import read_report
from openaudiocopy.outputs.wave import OutputIntegrityError, check_wave
from openaudiocopy.outputs.workspace import JobWorkspace

# Four explicit signed stereo frames include silence, +/-1 and both extrema.
# 147 repetitions make 588 frames, independent of the engine's unit constants.
SECTOR_A = bytes.fromhex("00000000 0100ffff ff7f0080 0080ff7f") * 147
SECTOR_B = bytes.fromhex("34127856") * 588
SECTOR_C = bytes.fromhex("feff0200") * 588
SOURCE_PCM = SECTOR_A + SECTOR_B + SECTOR_C + SECTOR_A + SECTOR_C


def fixture_drive(
    faults: tuple[ReadFault, ...] = (), *, latency: float = 0
) -> VirtualDrive:
    layout = disc_layout("literal-pcm-fixture", 0, 2, 5)
    return VirtualDrive(
        layout, MemoryPcm(SOURCE_PCM), faults=faults, read_latency=latency
    )


def bitwise_crc32(data: bytes) -> str:
    """Independent polynomial implementation, with no zlib or engine helper."""
    crc = 0xFFFFFFFF

    for value in data:
        crc ^= value

        for _ in range(8):
            crc = (crc >> 1) ^ (0xEDB88320 if crc & 1 else 0)

    return f"{crc ^ 0xFFFFFFFF:08X}"


@pytest.mark.parametrize("block_sectors", [1, 2, 3, 32, 1024])
def test_exact_pcm_and_checksums_are_independent_of_read_block_size(
    tmp_path: Path, block_sectors: int
) -> None:
    drive = fixture_drive()
    # Selection order is deliberately reversed. Geometry must still follow the disc.
    plan = make_plan(
        drive.info,
        drive.layout,
        [2, 1],
        {1: "A", 2: "B"},
        tmp_path,
        ExtractionSettings(SectorCount(block_sectors)),
    )
    events: list[JobProgress] = []
    result = run_extraction(plan, drive, CancellationToken(), events.append)

    assert result.phase == JobPhase.COMPLETED
    assert [track.number for track in result.tracks] == [1, 2]

    extracted = []

    for track, expected in zip(
        result.tracks, (SOURCE_PCM[:4704], SOURCE_PCM[4704:]), strict=True
    ):
        assert track.status == TrackStatus.WRITTEN
        assert track.output is not None and track.digest is not None

        with wave.open(str(track.output), "rb") as audio:
            assert audio.getparams()[:4] == (2, 2, 44100, len(expected) // 4)

            pcm = audio.readframes(audio.getnframes() + 1)

        assert pcm == expected
        assert track.digest.crc32 == bitwise_crc32(expected)
        assert track.digest.sha256 == hashlib.sha256(expected).hexdigest()
        assert {checksum.value for checksum in track.checksums} == {
            track.digest.crc32,
            track.digest.sha256,
        }
        assert all(checksum.run_id == result.job_id for checksum in track.checksums)
        assert all(checksum.origin == "openaudiocopy" for checksum in track.checksums)

        for checksum in track.checksums:
            assert checksum.coverage is not None
            assert checksum.coverage.disc_toc == plan.layout.toc_hash
            assert checksum.coverage.frame_count == len(expected) // 4

        assert track.output_checked
        assert track.accuraterip.status.value == "Not run"

        extracted.append(pcm)

    assert b"".join(extracted) == SOURCE_PCM
    assert [e.sequence for e in events] == list(range(1, len(events) + 1))
    assert sum(e.phase in TERMINAL_PHASES for e in events) == 1
    assert [e.work_done for e in events] == sorted(e.work_done for e in events)
    assert events[-1].work_done == events[-1].work_total
    assert result.directory is not None
    assert not list(result.directory.glob(".work*"))

    manifest = saved_manifest(result)

    assert manifest["result"]["phase"] == "Completed"
    assert manifest["plan"]["settings"]["read_sectors"] == block_sectors
    assert (
        manifest["result"]["tracks"][0]["passes"][0]["checksums"][0]["run_id"]
        == result.job_id
    )


@pytest.mark.parametrize(
    ("fault", "code"),
    [
        (FaultKind.READ_ERROR, "read_failed"),
        (FaultKind.MEDIA_CHANGE, "media_changed"),
    ],
)
def test_read_failures_never_publish_an_incomplete_wave(
    tmp_path: Path,
    fault: FaultKind,
    code: str,
) -> None:
    drive = fixture_drive((ReadFault(1, fault),))
    plan = plan_for(drive, [1, 2], tmp_path)
    result = run_extraction(plan, drive, CancellationToken())

    assert result.phase == JobPhase.FAILED
    assert result.failure is not None and result.failure.code == code
    assert result.tracks[0].status == TrackStatus.FAILED
    assert result.tracks[1].status == TrackStatus.NOT_STARTED
    assert not list(tmp_path.rglob("*.wav"))
    assert not list(plan.output_directory.rglob("*.pcm"))
    assert all(not track.output_checked for track in result.tracks)

    with drive.open(drive.layout.media_id):
        pass  # The failed job released its exclusive session.


def test_short_read_is_reported_in_its_track_and_the_rip_continues(
    tmp_path: Path,
) -> None:
    drive = fixture_drive((ReadFault(1, FaultKind.SHORT_READ),))
    plan = plan_for(drive, [1, 2], tmp_path)
    result = run_extraction(plan, drive, CancellationToken())

    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.tracks[0].status == TrackStatus.FAILED
    assert result.tracks[0].passes[-1].length_error == LengthError.MISSING_SAMPLES
    assert result.tracks[1].status == TrackStatus.WRITTEN
    # The incomplete track is never published.
    assert [path.name[:2] for path in plan.output_directory.rglob("*.wav")] == ["02"]
    assert not list(plan.output_directory.rglob("*.pcm"))

    assert result.log_path is not None
    log = read_report(result.log_path)
    first = log[log.index("Track  1\n") : log.index("Track  2\n")]
    assert "     Missing samples\n     Copy finished\n" in first
    assert "There were errors" in log


def test_timing_problem_is_reported_in_its_track_and_the_rip_continues(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = _VirtualSession.read

    def read(
        session: _VirtualSession,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        block = original(
            session, start, count, cancel, bypass_cache=bypass_cache, c2=c2
        )
        # The first track's commands return audio labelled one sector later.
        if start < 2:
            return replace(block, start=SectorAddress(start + 1))
        return block

    monkeypatch.setattr(_VirtualSession, "read", read)
    drive = fixture_drive()
    plan = plan_for(drive, [1, 2], tmp_path)
    result = run_extraction(plan, drive, CancellationToken())

    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.tracks[0].status == TrackStatus.FAILED
    assert result.tracks[0].passes[-1].position_failures
    assert result.tracks[1].status == TrackStatus.WRITTEN
    assert [path.name[:2] for path in plan.output_directory.rglob("*.wav")] == ["02"]

    assert result.log_path is not None
    log = read_report(result.log_path)
    first = log[log.index("Track  1\n") : log.index("Track  2\n")]
    assert "     Timing problem 0:00:00\n\n     Copy aborted\n" in first
    assert "There were errors" in log


@pytest.mark.parametrize(
    "phase", [JobPhase.READING, JobPhase.WRITING, JobPhase.CHECKING]
)
def test_cancellation_cleans_current_track_and_retains_completed_output(
    tmp_path: Path, phase: JobPhase
) -> None:
    drive = fixture_drive()
    plan = plan_for(drive, [1, 2], tmp_path)
    token = CancellationToken()
    events: list[JobProgress] = []

    def cancel_during_second_track(event: JobProgress) -> None:
        events.append(event)

        if event.track_number == 2 and event.phase == phase and event.track_done > 0:
            token.cancel()

    result = run_extraction(plan, drive, token, cancel_during_second_track)

    assert result.phase == JobPhase.CANCELLED
    assert result.tracks[0].status == TrackStatus.WRITTEN
    assert result.tracks[0].output is not None and result.tracks[0].output.exists()

    assert result.tracks[1].status == TrackStatus.CANCELLED
    assert result.tracks[1].output is None

    assert len(list(plan.output_directory.rglob("*.wav"))) == 1
    assert not list(plan.output_directory.rglob("*.pcm"))

    assert sum(e.phase in TERMINAL_PHASES for e in events) == 1

    assert result.directory is not None
    assert saved_manifest(result)["result"]["phase"] == "Cancelled"


def test_cancel_before_start_creates_no_files(tmp_path: Path) -> None:
    drive = fixture_drive()
    plan = plan_for(drive, [1], tmp_path)
    token = CancellationToken()
    token.cancel()
    result = run_extraction(plan, drive, token)

    assert result.phase == JobPhase.CANCELLED
    assert result.directory is None
    assert not [p for p in tmp_path.iterdir() if not p.name.startswith(".")]


def test_job_folder_collision_preserves_existing_content(tmp_path: Path) -> None:
    drive = fixture_drive()
    plan = plan_for(drive, [1], tmp_path)
    # Without a folder template the files go straight into the chosen folder.
    directory = plan.output_directory
    assert directory == tmp_path
    sentinel = directory / plan.output.files[0].filename
    sentinel.write_text("user data")
    with pytest.raises(FileExistsError, match=sentinel.name):
        run_extraction(plan, drive, CancellationToken())

    assert sentinel.read_text() == "user data"
    assert {path.name for path in directory.iterdir()} - {".oac-extractions"} == {
        sentinel.name
    }


def test_an_existing_job_folder_keeps_its_other_files(tmp_path: Path) -> None:
    drive = fixture_drive()
    plan = plan_for(drive, [1], tmp_path)
    directory = plan.output_directory
    assert directory == tmp_path
    sentinel = directory / "notes.txt"
    sentinel.write_text("user data")

    result = run_extraction(plan, drive, CancellationToken())

    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.directory == directory
    assert sentinel.read_text() == "user data"
    assert all(output.path.is_file() for output in result.outputs)


def test_publish_refuses_existing_file_even_inside_owned_folder(tmp_path: Path) -> None:
    drive = fixture_drive()
    plan = plan_for(drive, [1], tmp_path)
    workspace = JobWorkspace(plan)
    workspace.create()
    staged = workspace.staging / "new.wav"
    staged.write_bytes(b"new")
    target = workspace.directory / "01 - Untitled.wav"
    target.write_bytes(b"existing")

    with pytest.raises(FileExistsError):
        workspace.publish_group(((staged, target.name),), CancellationToken())

    assert target.read_bytes() == b"existing"
    assert staged.read_bytes() == b"new"

    workspace.cleanup()


def test_device_session_is_exclusive_and_cannot_outlive_its_context() -> None:
    drive = fixture_drive()

    with drive.open(drive.layout.media_id) as session:
        with pytest.raises(DeviceError) as error, drive.open(drive.layout.media_id):
            pass

        assert error.value.code == DeviceErrorCode.BUSY

    with pytest.raises(DeviceError, match="closed"):
        session.read(SectorAddress(0), SectorCount(1), CancellationToken())


def test_changed_layout_is_rejected_before_output(tmp_path: Path) -> None:
    drive = fixture_drive()
    plan = plan_for(drive, [1], tmp_path)
    changed = replace(drive.layout, media_id="replacement-disc")
    replacement = VirtualDrive(changed, MemoryPcm(SOURCE_PCM))
    result = run_extraction(plan, replacement, CancellationToken())

    assert result.failure is not None and result.failure.code == "media_changed"
    assert not [p for p in tmp_path.iterdir() if not p.name.startswith(".")]


def test_a_corrupt_source_is_not_mislabeled_as_verified(tmp_path: Path) -> None:
    drive = fixture_drive((ReadFault(1, FaultKind.CORRUPT),))
    plan = plan_for(drive, [1], tmp_path)
    result = run_extraction(plan, drive, CancellationToken())

    assert result.phase == JobPhase.COMPLETED

    track = result.tracks[0]

    assert track.output is not None

    with wave.open(str(track.output), "rb") as audio:
        assert audio.readframes(audio.getnframes()) != SOURCE_PCM[:4704]

    assert (
        track.output_checked
    )  # It matches the received stream, not the expected original audio.
    assert track.accuraterip.status.value == "Not run"


def test_payload_corruption_is_detected_on_reopen(tmp_path: Path) -> None:
    drive = fixture_drive()
    plan = plan_for(drive, [1], tmp_path)
    result = run_extraction(plan, drive, CancellationToken())
    track = result.tracks[0]

    assert track.output is not None and track.digest is not None

    content = bytearray(track.output.read_bytes())
    content[-1] ^= 1
    track.output.write_bytes(content)

    with pytest.raises(OutputIntegrityError, match="payload"):
        check_wave(track.output, track.digest, CancellationToken(), lambda _done: None)


def test_job_cannot_be_executed_twice(tmp_path: Path) -> None:
    drive = fixture_drive()
    plan = plan_for(drive, [1], tmp_path)
    job = ExtractionJob(plan, drive, CancellationToken())
    job.run()

    with pytest.raises(RuntimeError, match="only run once"):
        job.run()


def test_planning_rejects_invalid_selection_and_data_tracks(tmp_path: Path) -> None:
    drive = fixture_drive()

    for selected in ([], [3], [1, 1]):
        with pytest.raises(ValueError):
            plan_for(drive, selected, tmp_path)

    data = replace(drive.layout.tracks[1], kind=TrackKind.DATA)
    layout = replace(drive.layout, tracks=(drive.layout.tracks[0], data))

    with pytest.raises(ValueError, match="audio"):
        make_plan(drive.info, layout, [2], {}, tmp_path)


def test_pcm_alignment_and_literal_crc_known_answer() -> None:
    assert bitwise_crc32(b"123456789") == "CBF43926"

    checksum = PcmChecksums()

    assert checksum.digest().sha256 == (
        "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    )

    with pytest.raises(ValueError, match="whole stereo"):
        checksum.update(b"123")

    checksum.update(SECTOR_A)

    assert checksum.digest().crc32 == bitwise_crc32(SECTOR_A)


def test_filenames_cannot_escape_destination() -> None:
    name = output_filename(1, "../../CON:<bad>\\name?")

    assert "/" not in name and "\\" not in name and ":" not in name
    assert name.startswith("01 - ") and name.endswith(".wav")
    assert len(output_filename(99, "🎵" * 200).encode("utf-8")) <= 255


def test_output_failure_is_reported_in_its_track_and_the_rip_continues(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drive = fixture_drive()
    plan = plan_for(drive, [1, 2], tmp_path)
    original = publication.place

    def fail_first(staged: Path, destination: Path) -> None:
        if destination.name.startswith("01"):
            raise OSError("Simulated destination failure")

        original(staged, destination)

    monkeypatch.setattr(publication, "place", fail_first)
    result = run_extraction(plan, drive, CancellationToken())

    # As in EAC, the next track is still read and written.
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.failure is None
    assert result.tracks[0].status == TrackStatus.FAILED
    assert result.tracks[1].status == TrackStatus.WRITTEN
    assert [path.name[:2] for path in plan.output_directory.rglob("*.wav")] == ["02"]
    assert not list(plan.output_directory.rglob("*.pcm"))
    assert [error.path.name[:2] for error in result.output_errors] == ["01"]
    assert result.directory is not None and result.log_path is not None

    # A file write error alone keeps "Copy OK" but sets "There were errors".
    log = read_report(result.log_path)
    first = log[log.index("Track  1\n") : log.index("Track  2\n")]
    assert "     File write error\n" in first
    assert "     Copy OK\n" in first
    assert "There were errors" in log
    assert "Output not published: 01" in log

    manifest = saved_manifest(result)
    assert manifest["result"]["phase"] == "Completed"
    assert manifest["result"]["output_errors"][0]["message"] == (
        "Simulated destination failure"
    )


@pytest.mark.process
def test_headless_core_imports_do_not_load_qt() -> None:
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; import openaudiocopy.core.jobs.runner; "
            "import openaudiocopy.devices.virtual; "
            "assert not any(name.startswith('PySide6') for name in sys.modules)",
        ],
        check=True,
    )
