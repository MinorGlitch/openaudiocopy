"""Range and index outputs checked against independent, explicitly addressed PCM."""

import hashlib
import wave
import zlib
from dataclasses import replace
from pathlib import Path

import pytest
from support.audio import read_wave
from support.drives import UnreadableSectorsDrive
from support.extraction_jobs import run_extraction, saved_manifest
from support.indexed_disc import PCM, indexed_drive, interval

from openaudiocopy.application.extraction import extraction_service
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, JobProgress, PassStatus, TrackStatus
from openaudiocopy.core.models.audio import GapPolicy, MissingSamples
from openaudiocopy.core.models.disc import (
    DiscLayout,
    DiscSession,
    DiscTrack,
    TrackIndex,
    TrackKind,
)
from openaudiocopy.core.models.naming import NamingSettings
from openaudiocopy.core.models.operation import ExtractionOperation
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
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive
from openaudiocopy.outputs.logfile import read_report, report_bytes
from openaudiocopy.outputs.report import result_text


@pytest.mark.parametrize("block", [1, 3, 32])
@pytest.mark.parametrize("gaps", list(GapPolicy))
def test_indices_keep_own_gaps_and_read_real_tracks_once(
    tmp_path: Path, block: int, gaps: GapPolicy
) -> None:
    drive = indexed_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [2, 1],
        {1: "A", 2: "B"},
        tmp_path,
        ExtractionSettings(
            read_sectors=SectorCount(block), use_accuraterip=False, gap_policy=gaps
        ),
        output_mode=OutputMode.INDICES,
        operation=ExtractionOperation.TEST_COPY,
    )
    events = []
    result = run_extraction(plan, drive, CancellationToken(), events.append)
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert [o.path.name for o in result.outputs] == [
        "01.00 - A.wav",
        "01.01 - A.wav",
        "01.02 - A.wav",
        "02.00 - B.wav",
        "02.01 - B.wav",
        "02.02 - B.wav",
    ]
    assert b"".join(read_wave(o.path) for o in result.outputs) == PCM
    assert [t.number for t in result.tracks] == [1, 2]
    assert all(
        t.status == TrackStatus.WRITTEN and t.output_checked for t in result.tracks
    )
    assert all(len(t.passes) == 2 for t in result.tracks)
    for output, start in zip(result.outputs, range(0, 12, 2), strict=True):
        expected = PCM[start * 2352 : (start + 2) * 2352]
        assert read_wave(output.path) == expected
        for read in result.file_passes:
            if read.file.filename == output.source_filename:
                assert read.status == PassStatus.COMPLETE
                assert read.digest is not None
                assert read.digest.crc32 == f"{zlib.crc32(expected):08X}"
    assert [e.work_done for e in events] == sorted(e.work_done for e in events)
    assert events[-1].work_done == events[-1].work_total == 12 * 588 * 4
    text = result_text(result)
    assert "Track  1, Index  0" in text
    assert "Gap handling" not in text
    assert "Copy CRC" not in text  # EAC's index report has separate track verification.


@pytest.mark.parametrize(("start", "end"), [(0, 1), (1, 11), (6, 8), (0, 12)])
@pytest.mark.parametrize("correction", [-47, 0, 47])
def test_range_exact_pcm_crc_and_direct_save_path(
    tmp_path: Path, start: int, end: int, correction: int
) -> None:
    drive = indexed_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [],
        {},
        tmp_path,
        ExtractionSettings(
            read_offset_frames=SampleFrameOffset(correction),
            missing_samples=MissingSamples.PAD_SILENCE,
            use_accuraterip=False,
        ),
        output_mode=OutputMode.RANGE,
        selection=interval(start, end),
        range_name="My selection",
        operation=ExtractionOperation.TEST_COPY,
    )
    result = run_extraction(plan, drive, CancellationToken())
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.directory == tmp_path
    first, last = start * 588 + correction, end * 588 + correction
    expected = (
        bytes(max(0, -first) * 4)
        + PCM[max(0, first) * 4 : min(12 * 588, last) * 4]
        + bytes(max(0, last - 12 * 588) * 4)
    )
    assert result.outputs[0].path == tmp_path / "My selection.wav"
    assert read_wave(result.outputs[0].path) == expected
    assert result.log_path == tmp_path / "My selection.log"
    assert result.log_path is not None
    text = read_report(result.log_path)
    assert "Range status and errors" in text
    assert f"Selected range   (Sectors {start}-{end - 1})\n" in text
    assert f"Test CRC {zlib.crc32(expected):08X}" in text
    assert f"Copy CRC {zlib.crc32(expected):08X}" in text
    assert "Gap handling" not in text
    assert (tmp_path / "My selection.json").is_file()
    manifest = saved_manifest(result)
    assert (
        manifest["result"]["file_passes"][0]["digest"]["sha256"]
        == hashlib.sha256(expected).hexdigest()
    )
    assert not list(tmp_path.glob(".work*"))


def test_range_keeps_following_pregap_in_real_track_verification(
    tmp_path: Path,
) -> None:
    drive = indexed_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [],
        {},
        tmp_path,
        ExtractionSettings(use_ctdb=True),
        output_mode=OutputMode.RANGE,
        selection=interval(0, 12),
    )
    assert plan.complete_program
    assert plan.tracks[0].audio.output == interval(0, 8)
    assert plan.tracks[1].audio.output == interval(8, 12)
    assert all(plan.verifies_track(t) for t in plan.tracks)
    assert sum(plan.read_range(t).frames for t in plan.tracks) == 12 * 588


def test_partial_range_is_incomplete_without_extra_verification_reads(
    tmp_path: Path,
) -> None:
    drive = indexed_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [],
        {},
        tmp_path,
        ExtractionSettings(use_ctdb=True),
        output_mode=OutputMode.RANGE,
        selection=interval(3, 11),
    )
    assert not plan.complete_program
    assert sum(plan.read_range(t).frames for t in plan.tracks) == 8 * 588
    result = run_extraction(plan, drive, CancellationToken())
    assert result.phase == JobPhase.COMPLETED
    assert all(
        t.accuraterip.status == VerificationStatus.INCOMPLETE for t in result.tracks
    )
    assert read_wave(result.outputs[0].path) == PCM[3 * 2352 : 11 * 2352]


def test_an_existing_log_gets_the_new_report_appended(tmp_path: Path) -> None:
    drive = indexed_drive()
    earlier = report_bytes("Report of an earlier extraction\n")
    log = tmp_path / "Range.log"
    log.write_bytes(earlier)
    plan = make_plan(
        drive.info,
        drive.layout,
        [],
        {},
        tmp_path,
        output_mode=OutputMode.RANGE,
        selection=interval(0, 1),
    )

    result = run_extraction(plan, drive, CancellationToken())

    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.log_path == log
    data = log.read_bytes()
    assert data.startswith(earlier)
    text = read_report(log)
    assert text.startswith("Report of an earlier extraction")
    assert "-" * 60 in text
    assert "Range status and errors" in text.split("-" * 60, 1)[1]


# A log is appended to; a file that is not a rip manifest is never replaced.
@pytest.mark.parametrize("suffix", [".wav", ".json"])
def test_range_refuses_existing_outputs_before_reading(
    tmp_path: Path, suffix: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    drive = indexed_drive()
    existing = tmp_path / ("Range" + suffix)
    existing.write_bytes(b"keep this")
    plan = make_plan(
        drive.info,
        drive.layout,
        [],
        {},
        tmp_path,
        output_mode=OutputMode.RANGE,
        selection=interval(0, 1),
    )

    def no_reads(*_args: object, **_kwargs: object) -> None:
        pytest.fail("Existing destination must be refused before opening the drive")

    monkeypatch.setattr(drive, "open", no_reads)
    with pytest.raises(FileExistsError):
        run_extraction(plan, drive, CancellationToken())
    assert existing.read_bytes() == b"keep this"
    assert set(tmp_path.iterdir()) == {existing, tmp_path / ".oac-extractions"}


def test_range_publication_refuses_manifest_created_during_reading(
    tmp_path: Path,
) -> None:
    drive = indexed_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [],
        {},
        tmp_path,
        output_mode=OutputMode.RANGE,
        selection=interval(0, 1),
    )
    manifest = tmp_path / plan.manifest_filename

    def collide(event: JobProgress) -> None:
        if event.phase == JobPhase.READING and not manifest.exists():
            manifest.write_bytes(b"other extraction")

    result = run_extraction(plan, drive, CancellationToken(), collide)
    assert result.phase == JobPhase.FAILED
    assert manifest.read_bytes() == b"other extraction"
    assert not result.outputs
    assert not (tmp_path / "Range.wav").exists()
    assert not (tmp_path / "Range.log").exists()
    with extraction_service(plan) as tasks:
        pending = tasks.store.load(plan.job_id)
    assert pending.can_finish and pending.working.is_dir()


def test_index_naming_and_unknown_indices_fail_before_extraction(
    tmp_path: Path,
) -> None:
    drive = indexed_drive()
    with pytest.raises(ValueError, match="track-number token"):
        make_plan(
            drive.info,
            drive.layout,
            [1],
            {},
            tmp_path,
            output_mode=OutputMode.INDICES,
            naming=NamingSettings(track="%title%"),
        )
    layout = replace(
        drive.layout,
        tracks=(
            replace(drive.layout.tracks[0], indices_complete=False),
            drive.layout.tracks[1],
        ),
    )
    with pytest.raises(ValueError, match="Discover gaps and indices"):
        make_plan(drive.info, layout, [1], {}, tmp_path, output_mode=OutputMode.INDICES)


def test_range_rejects_data_and_inter_session_space(tmp_path: Path) -> None:
    drive = indexed_drive()
    layouts = (
        DiscLayout(
            "mixed",
            (
                DiscTrack(1, SectorAddress(0), SectorAddress(4)),
                DiscTrack(2, SectorAddress(4), SectorAddress(8), kind=TrackKind.DATA),
            ),
            SectorAddress(8),
        ),
        DiscLayout(
            "sessions",
            (
                DiscTrack(1, SectorAddress(0), SectorAddress(4)),
                DiscTrack(2, SectorAddress(10), SectorAddress(14)),
            ),
            SectorAddress(14),
            sessions=(
                DiscSession(1, 1, 1, SectorAddress(4)),
                DiscSession(2, 2, 2, SectorAddress(14)),
            ),
        ),
    )
    for layout in layouts:
        with pytest.raises(ValueError, match="crosses data"):
            make_plan(
                drive.info,
                layout,
                [],
                {},
                tmp_path,
                output_mode=OutputMode.RANGE,
                selection=interval(3, 6),
            )


def test_indices_preserve_confirmed_negative_first_pregap(
    tmp_path: Path,
) -> None:
    drive = indexed_drive()
    first = replace(
        drive.layout.tracks[0],
        indices=(
            TrackIndex(0, SectorAddress(-2)),
            TrackIndex(1, SectorAddress(2)),
            TrackIndex(2, SectorAddress(4)),
        ),
    )
    drive = VirtualDrive(
        replace(drive.layout, tracks=(first, drive.layout.tracks[1])),
        MemoryPcm(bytes(2 * 2352) + PCM, origin=SampleFramePosition(-2 * 588)),
    )
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False),
        output_mode=OutputMode.INDICES,
    )
    assert plan.tracks[0].audio.output == interval(-2, 6)
    result = run_extraction(plan, drive, CancellationToken())
    assert result.phase == JobPhase.COMPLETED
    assert (
        b"".join(read_wave(o.path) for o in result.outputs)
        == bytes(2 * 2352) + PCM[: 6 * 2352]
    )


@pytest.mark.parametrize("mode", [OutputMode.RANGE, OutputMode.INDICES])
@pytest.mark.parametrize("failure", ["read", "cancel", "write"])
def test_selected_failure_never_publishes_partial_audio(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: OutputMode, failure: str
) -> None:
    from openaudiocopy.core.jobs import runner
    from openaudiocopy.devices.virtual import FaultKind, ReadFault

    source = indexed_drive()
    faults = (ReadFault(2, FaultKind.READ_ERROR),) if failure == "read" else ()
    drive = VirtualDrive(source.layout, MemoryPcm(PCM), faults=faults)
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(read_sectors=SectorCount(1), use_accuraterip=False),
        output_mode=mode,
        selection=interval(0, 6) if mode == OutputMode.RANGE else None,
    )
    token = CancellationToken()

    def progress(event: object) -> None:
        if failure == "cancel" and getattr(event, "track_done", 0):
            token.cancel()

    def fail_write(**kwargs: object) -> None:
        raise OSError("output volume unavailable")

    if failure == "write":
        monkeypatch.setattr(runner, "publish_wave", fail_write)
    result = run_extraction(plan, drive, token, progress)
    # A file that cannot be written is reported in its item; the run finishes.
    expected = {
        "read": JobPhase.FAILED,
        "cancel": JobPhase.CANCELLED,
        "write": JobPhase.COMPLETED,
    }
    assert result.phase == expected[failure]
    assert not result.outputs
    if failure == "write":
        assert result.output_errors and result.log_path is not None
        assert "     File write error\n" in read_report(result.log_path)
    assert not list(plan.output_directory.rglob("*.wav"))
    assert all(p.status != PassStatus.READING for p in result.file_passes)
    assert all(t.status != TrackStatus.WRITTEN for t in result.tracks)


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
    result = run_extraction(plan, drive, CancellationToken())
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
    result = run_extraction(plan, drive, CancellationToken())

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
    program = log.split("Track  1, Index  1", 1)[1].split("End of status report")[0]
    assert "     Suspicious position 0:00:00" in gap.splitlines()
    assert "Suspicious position" not in program
    assert "There were errors" in log
