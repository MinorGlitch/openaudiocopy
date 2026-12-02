"""Independent pass results, interruption, cache handling and output ownership."""

import hashlib
import wave
from dataclasses import replace
from pathlib import Path

import pytest
from support.copy_passes import PCM, drive_for_test
from support.extraction_jobs import run_extraction, saved_manifest
from support.grids import all_pairs

from openaudiocopy.application.extraction import extraction_service
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.comparison import compare_passes
from openaudiocopy.core.jobs.model import (
    JobPhase,
    JobProgress,
    PassComparison,
    PassStatus,
    TrackStatus,
)
from openaudiocopy.core.models.audio import GapPolicy, MissingSamples
from openaudiocopy.core.models.checksums import (
    ChecksumComparison,
    ChecksumPurpose,
    compare_checksums,
)
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.recovery import ReadMode, RecoveryQuality, SecureSettings
from openaudiocopy.core.models.units import (
    SampleFrameOffset,
    SectorCount,
)
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import FaultKind, ReadFault
from openaudiocopy.outputs.logfile import read_report
from openaudiocopy.outputs.report import result_text


@pytest.mark.parametrize(
    ("mode", "gaps", "block", "image"),
    all_pairs(
        list(ReadMode),
        list(GapPolicy),
        [1, 7],
        [False, True],
    ),
)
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
    result = run_extraction(plan, drive, CancellationToken(), events.append)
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
    assert not list(plan.output_directory.rglob("*.pcm"))
    assert result.log_path and read_report(result.log_path) == result_text(result)


def test_test_only_writes_log_but_no_audio(tmp_path: Path) -> None:
    drive = drive_for_test()
    plan = make_plan(
        drive.info, drive.layout, [2], {}, tmp_path, operation=ExtractionOperation.TEST
    )
    result = run_extraction(plan, drive, CancellationToken())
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
    result = run_extraction(plan, drive, CancellationToken())
    assert result.phase == JobPhase.COMPLETED
    assert result.tracks[0].comparison == expected
    assert f"Track 01 Test & Copy: {expected.value}" in result.warnings
    # The log states the comparison in the track's own lines, once.
    stated = f"Test and copy: {expected.value}"
    if expected == PassComparison.MISMATCH:
        stated = "Test and copy results do not match"
    assert result_text(result).count(stated) == 1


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
    result = run_extraction(plan, drive, CancellationToken())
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

    result = run_extraction(plan, drive, token, progress)
    assert result.phase == JobPhase.CANCELLED
    assert result.tracks[0].passes[0].status == PassStatus.CANCELLED
    assert result.tracks[0].pass_result(ReadPass.COPY) is None
    assert not result.outputs and not list(plan.output_directory.rglob("*.pcm"))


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
    result = run_extraction(plan, drive, CancellationToken())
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
    result = run_extraction(plan, drive, CancellationToken())
    assert result.phase == JobPhase.FAILED
    assert result.tracks[0].passes[0].status == PassStatus.FAILED
    assert result.log_path and "Test pass: Failed" in read_report(result.log_path)
    assert result.directory is not None
    saved = saved_manifest(result)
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
    track = run_extraction(plan, drive, CancellationToken()).tracks[0]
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

    def fail(*args: object, **kwargs: object) -> None:
        raise OSError("log disk failure")

    monkeypatch.setattr(
        "openaudiocopy.application.extraction_tasks.publication.extend_report", fail
    )
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        operation=ExtractionOperation.TEST_COPY,
    )
    result = run_extraction(plan, drive, CancellationToken())
    assert result.failure is not None and result.failure.code == "publication"
    assert result.phase == JobPhase.FAILED
    assert result.log_path is None and not result.outputs
    with extraction_service(plan) as tasks:
        pending = tasks.store.load(plan.job_id)
    assert pending.can_finish and pending.working.is_dir()
    assert not list(plan.output_directory.glob("*.wav"))
