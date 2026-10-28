"""Independent pass evidence, interruption, cache handling and output ownership."""

import hashlib
import json
import struct
import wave
from dataclasses import replace
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.comparison import compare_passes
from openaudiocopy.core.jobs.model import (
    JobPhase,
    JobProgress,
    PassComparison,
    PassStatus,
    TrackStatus,
)
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.audio import GapPolicy, MissingSamples
from openaudiocopy.core.models.checksums import (
    ChecksumComparison,
    ChecksumPurpose,
    compare_checksums,
)
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, TrackIndex
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.recovery import ReadMode, RecoveryQuality, SecureSettings
from openaudiocopy.core.models.units import (
    SampleFrameOffset,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import FaultKind, MemoryPcm, ReadFault, VirtualDrive
from openaudiocopy.outputs.logfile import read_report
from openaudiocopy.outputs.report import result_text
from openaudiocopy.outputs.workspace import JobWorkspace

PCM = b"".join(struct.pack("<I", i * 2654435761 & 0xFFFFFFFF) for i in range(588 * 8))


def drive_for_test(
    *,
    faults: tuple[ReadFault, ...] = (),
    cache: bool = False,
    bypass: bool = True,
    c2: bool = True,
) -> VirtualDrive:
    layout = DiscLayout(
        "test-copy",
        (
            DiscTrack(1, SectorAddress(0), SectorAddress(4)),
            DiscTrack(
                2,
                SectorAddress(4),
                SectorAddress(8),
                indices=(TrackIndex(0, SectorAddress(3)),),
            ),
        ),
        SectorAddress(8),
    )
    return VirtualDrive(
        layout,
        MemoryPcm(PCM),
        faults=faults,
        caches_audio=cache,
        supports_cache_bypass=bypass,
        supports_c2=c2,
    )


@pytest.mark.parametrize("mode", list(ReadMode))
@pytest.mark.parametrize("gaps", list(GapPolicy))
@pytest.mark.parametrize("block", [1, 7])
@pytest.mark.parametrize("image", [False, True])
def test_two_reads_share_ranges_and_only_copy_creates_audio(
    tmp_path: Path, mode: ReadMode, gaps: GapPolicy, block: int, image: bool
) -> None:
    drive = drive_for_test()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(
            read_sectors=SectorCount(block),
            gap_policy=gaps,
            use_accuraterip=False,
            read_mode=mode,
        ),
        operation=ExtractionOperation.TEST_COPY,
        output_mode=OutputMode.IMAGE if image else OutputMode.TRACKS,
    )
    events: list[JobProgress] = []
    result = ExtractionJob(plan, drive, CancellationToken(), events.append).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    for track, planned in zip(result.tracks, plan.tracks, strict=True):
        expected = PCM[planned.audio.output.start * 4 : planned.audio.output.end * 4]
        assert track.comparison == PassComparison.MATCH
        assert [p.kind for p in track.passes] == [ReadPass.TEST, ReadPass.COPY]
        assert all(
            p.digest and p.digest.sha256 == hashlib.sha256(expected).hexdigest()
            for p in track.passes
        )
        assert all(
            p.status == PassStatus.COMPLETE and p.independent for p in track.passes
        )
        assert {c.purpose for c in track.checksums} == {
            ChecksumPurpose.TEST,
            ChecksumPurpose.COPY,
        }
    for output, file in zip(result.outputs, plan.output.files, strict=True):
        expected = b"".join(
            PCM[s.source.start * 4 : s.source.end * 4] for s in file.spans
        )
        with wave.open(str(output.path), "rb") as wav:
            assert wav.readframes(wav.getnframes()) == expected
    assert [e.work_done for e in events] == sorted(e.work_done for e in events)
    assert events[-1].work_done == events[-1].work_total == plan.total_work
    assert JobPhase.TESTING in {e.phase for e in events}
    assert not list(tmp_path.rglob("*.pcm"))
    assert result.log_path and read_report(result.log_path) == result_text(result)


def test_test_only_writes_log_but_no_audio(tmp_path: Path) -> None:
    drive = drive_for_test()
    plan = make_plan(
        drive.info, drive.layout, [2], {}, tmp_path, operation=ExtractionOperation.TEST
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.phase == JobPhase.COMPLETED
    assert result.tracks[0].status == TrackStatus.TESTED
    assert not result.outputs and not result.cue_sheets
    assert result.tracks[0].pass_result(ReadPass.COPY) is None
    assert not any(
        p.suffix in (".wav", ".pcm", ".cue", ".flac") for p in tmp_path.rglob("*")
    )
    assert result.log_path and "Test CRC " in read_report(result.log_path)
    assert "Copy CRC " not in result_text(result)


@pytest.mark.parametrize(
    "cache,bypass,expected",
    [
        (False, True, PassComparison.MISMATCH),
        (True, True, PassComparison.MISMATCH),
        (True, False, PassComparison.UNCONFIRMED),
    ],
)
def test_cached_corruption_is_not_accepted_as_independent_agreement(
    tmp_path: Path, cache: bool, bypass: bool, expected: PassComparison
) -> None:
    drive = drive_for_test(
        faults=(ReadFault(1, FaultKind.CORRUPT),), cache=cache, bypass=bypass
    )
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        operation=ExtractionOperation.TEST_COPY,
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.phase == JobPhase.COMPLETED
    assert result.tracks[0].comparison == expected
    assert result.warnings and expected.value in result_text(result)


@pytest.mark.parametrize("offset", [-1, 1])
def test_identical_padding_does_not_establish_complete_agreement(
    tmp_path: Path, offset: int
) -> None:
    drive = drive_for_test()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(
            read_offset_frames=SampleFrameOffset(offset),
            missing_samples=MissingSamples.PAD_SILENCE,
        ),
        operation=ExtractionOperation.TEST_COPY,
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    track = result.tracks[0 if offset < 0 else 1]
    assert track.comparison == PassComparison.INCOMPLETE
    assert (
        compare_checksums(track.passes[0].checksums[0], track.passes[1].checksums[0])
        == ChecksumComparison.NOT_COMPARABLE
    )


def test_cancel_between_passes_does_not_start_copy(tmp_path: Path) -> None:
    drive = drive_for_test()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        operation=ExtractionOperation.TEST_COPY,
    )
    token = CancellationToken()

    def progress(event: JobProgress) -> None:
        if event.phase == JobPhase.TESTING and event.track_done == event.track_total:
            token.cancel()

    result = ExtractionJob(plan, drive, token, progress).run()
    assert result.phase == JobPhase.CANCELLED
    assert result.tracks[0].passes[0].status == PassStatus.CANCELLED
    assert result.tracks[0].pass_result(ReadPass.COPY) is None
    assert not result.outputs and not list(tmp_path.rglob("*.pcm"))


@pytest.mark.parametrize("fault", [FaultKind.READ_ERROR, FaultKind.MEDIA_CHANGE])
def test_failed_copy_preserves_test_result(tmp_path: Path, fault: FaultKind) -> None:
    drive = drive_for_test(faults=(ReadFault(2, fault),))
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        operation=ExtractionOperation.TEST_COPY,
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.phase == JobPhase.FAILED
    test, copy = result.tracks[0].passes
    assert test.status == PassStatus.COMPLETE and test.digest
    assert copy.status == PassStatus.FAILED and copy.digest is None
    assert result.tracks[0].comparison == PassComparison.INCOMPLETE
    assert not result.outputs


def test_reader_initialization_failure_terminates_pass_and_log(tmp_path: Path) -> None:
    drive = drive_for_test(c2=False)
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(
            read_mode=ReadMode.SECURE,
            secure=SecureSettings(RecoveryQuality.LOW, use_c2=True),
        ),
        operation=ExtractionOperation.TEST_COPY,
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.phase == JobPhase.FAILED
    assert result.tracks[0].passes[0].status == PassStatus.FAILED
    assert result.log_path and "Test pass: Failed" in read_report(result.log_path)
    assert result.directory is not None
    saved = json.loads((result.directory / "job.json").read_text())
    assert saved["result"]["tracks"][0]["passes"][0]["status"] == "Failed"


def test_comparison_rejects_different_coverage(tmp_path: Path) -> None:
    drive = drive_for_test()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        operation=ExtractionOperation.TEST_COPY,
    )
    track = ExtractionJob(plan, drive, CancellationToken()).run().tracks[0]
    test, copy = track.passes
    original = copy.checksums[0]
    assert original.coverage
    altered = replace(
        original, coverage=replace(original.coverage, read_offset_frames=1)
    )
    assert (
        compare_passes(
            replace(
                track,
                passes=(test, replace(copy, checksums=(altered, *copy.checksums[1:]))),
            )
        )
        == PassComparison.NOT_COMPARABLE
    )


def test_log_failure_is_visible_and_audio_remains_valid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drive = drive_for_test()

    def fail(*args: object) -> None:
        raise OSError("log disk failure")

    monkeypatch.setattr(JobWorkspace, "write_log", fail)
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        operation=ExtractionOperation.TEST_COPY,
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.failure is not None and result.directory is not None
    assert result.phase == JobPhase.FAILED and result.failure.code == "log_failed"
    assert result.log_path is None and result.outputs[0].path.is_file()
    assert (
        json.loads((result.directory / "job.json").read_text())["result"]["failure"][
            "code"
        ]
        == "log_failed"
    )
