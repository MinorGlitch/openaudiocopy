"""Retry through the real correction, output, logging and publication pipeline."""

import json
import os
import wave
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from core.test_secure_reader import LOW, PCM, drive
from core.test_test_copy import drive_for_test
from recovery.jobs import resume_job, start_job

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock, ReadSession
from openaudiocopy.core.extraction.secure.alignment import Anchor
from openaudiocopy.core.extraction.secure.reconstruction import Reconstruction
from openaudiocopy.core.jobs.model import JobPhase, JobProgress
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.recovery import ReadMode, RecoveryQuality
from openaudiocopy.core.models.units import SampleRange
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import FaultKind, ReadFault
from openaudiocopy.outputs.logfile import read_report
from openaudiocopy.outputs.report import result_text


@pytest.mark.parametrize("operation", list(ExtractionOperation))
@pytest.mark.parametrize("image", (False, True))
def test_retry_publishes_in_the_original_folder_and_keeps_failed_report(
    tmp_path: Path, operation: ExtractionOperation, image: bool
) -> None:
    source = drive(
        tuple(
            ReadFault(i, FaultKind.CORRUPT, corrupt_frames=(1183,), disc_relative=True)
            for i in range(5, 21, 2)
        )
    )
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(read_mode=ReadMode.SECURE, secure=LOW),
        operation=operation,
        output_mode=OutputMode.IMAGE if image else OutputMode.TRACKS,
    )
    previous = start_job(plan, source, CancellationToken())
    assert previous.phase == JobPhase.FAILED and previous.saved_audio is not None
    assert previous.log_path is not None
    original_log = read_report(previous.log_path)
    outcome = resume_job(
        plan, drive(), RecoveryQuality.MEDIUM, CancellationToken(), lambda _event: None
    )
    result = outcome.result
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.directory == plan.output_directory
    assert result.log_path is not None and read_report(result.log_path) == result_text(
        result
    )
    assert result_text(result).startswith(original_log)
    assert result.earlier_attempts[0].phase == JobPhase.FAILED
    assert result.earlier_attempts[0].failure == previous.failure
    data = json.loads((plan.output_directory / plan.manifest_filename).read_text())
    assert data["result"]["earlier_attempts"][0]["phase"] == JobPhase.FAILED
    assert data["result"]["phase"] == JobPhase.COMPLETED
    if operation.writes_audio:
        assert len(result.outputs) == 1
        assert result.outputs[0].path.parent == plan.output_directory
        with wave.open(str(result.outputs[0].path), "rb") as output:
            assert output.readframes(output.getnframes()) == PCM
    else:
        assert not result.outputs
    assert not list(plan.output_directory.glob(".retry-*"))
    assert result.saved_audio is None
    assert not previous.saved_audio.path.exists()


def test_retry_keeps_an_already_published_track_and_checks_changes(
    tmp_path: Path,
) -> None:
    source = drive_for_test(
        faults=tuple(
            ReadFault(
                i,
                FaultKind.C2_ERROR,
                c2_masks=((4 * 588 + 10, 0xF),),
                disc_relative=True,
            )
            # Keep the disc-relative fault active across grouped initial reads
            # as well as the complete retry budget for the damaged block.
            for i in range(1, 128)
        )
    )
    plan = make_plan(
        source.info,
        source.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(read_mode=ReadMode.SECURE, secure=replace(LOW, use_c2=True)),
    )
    previous = start_job(plan, source, CancellationToken())
    assert previous.phase == JobPhase.FAILED and len(previous.outputs) == 1
    path = previous.outputs[0].path
    original = path.read_bytes()
    identity = path.stat()
    path.write_bytes(b"changed")
    with pytest.raises(ValueError, match="Completed output changed"):
        resume_job(
            plan,
            drive_for_test(),
            RecoveryQuality.MEDIUM,
            CancellationToken(),
            lambda _event: None,
        )
    assert path.read_bytes() == b"changed"
    path.write_bytes(original)
    os.utime(path, ns=(identity.st_atime_ns, identity.st_mtime_ns))
    outcome = resume_job(
        plan,
        drive_for_test(),
        RecoveryQuality.MEDIUM,
        CancellationToken(),
        lambda _event: None,
    )
    assert outcome.result.phase == JobPhase.COMPLETED, outcome.result.failure
    assert len(outcome.result.outputs) == 2
    assert path.read_bytes() == original
    assert outcome.result.saved_audio is None
    assert path.read_bytes() == original


def test_retry_verifies_a_replacement_insertion_before_replaying(
    tmp_path: Path,
) -> None:
    source = drive(tuple(ReadFault(i, FaultKind.CORRUPT) for i in range(1, 17, 2)))
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(read_mode=ReadMode.SECURE, secure=LOW),
    )
    previous = start_job(plan, source, CancellationToken())
    assert previous.saved_audio is not None
    replacement = drive()
    replacement._layout = replace(replacement.layout, media_id="another-insertion")
    outcome = resume_job(
        plan,
        replacement,
        RecoveryQuality.MEDIUM,
        CancellationToken(),
        lambda _event: None,
    )
    assert outcome.result.phase == JobPhase.COMPLETED
    assert outcome.result.failure is None


def test_retry_cancellation_keeps_the_new_checkpoint(tmp_path: Path) -> None:
    source = drive(tuple(ReadFault(i, FaultKind.CORRUPT) for i in range(1, 17, 2)))
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(read_mode=ReadMode.SECURE, secure=LOW),
    )
    previous = start_job(plan, source, CancellationToken())
    assert previous.phase == JobPhase.FAILED
    token = CancellationToken()

    def progress(event: JobProgress) -> None:
        if event.recovery is not None and event.recovery.attempt >= 17:
            token.cancel()

    outcome = resume_job(plan, drive(), RecoveryQuality.MEDIUM, token, progress)
    assert outcome.result.phase == JobPhase.CANCELLED
    assert not outcome.result.outputs
    assert outcome.result.saved_audio is not None
    assert outcome.result.saved_audio.attempts[0].attempts == 17
    assert not list(plan.output_directory.glob(".retry-*"))


@pytest.mark.parametrize("quality", (RecoveryQuality.MEDIUM, RecoveryQuality.HIGH))
def test_cancelled_retry_can_finish_the_same_budget_without_losing_measurements(
    tmp_path: Path, quality: RecoveryQuality
) -> None:
    from openaudiocopy.application.recovery.retry import retry_qualities

    faults = tuple(ReadFault(i, FaultKind.CORRUPT) for i in range(1, 17, 2))
    source = drive(faults)
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(read_mode=ReadMode.SECURE, secure=LOW),
    )
    previous = start_job(plan, source, CancellationToken())
    first_read = previous.tracks[0].passes[0]
    first_metrics = previous.file_passes[0].measurements
    token = CancellationToken()

    def progress(event: JobProgress) -> None:
        if event.recovery is not None and event.recovery.attempt >= 17:
            token.cancel()

    interrupted = resume_job(plan, drive(), quality, token, progress)
    result = interrupted.result
    assert result.phase == JobPhase.CANCELLED
    assert result.saved_audio is not None
    assert result.saved_audio.attempts[0].attempts == 17
    assert retry_qualities(interrupted.plan, result)[0] == quality
    assert result.tracks[0].passes[0].read_commands == first_read.read_commands + 1
    assert result.tracks[0].passes[0].duration_seconds > first_read.duration_seconds
    assert (
        result.file_passes[0].measurements.requested_sectors
        == first_metrics.requested_sectors + 2
    )
    assert not result.outputs and not result.cue_sheets
    assert result.log_path is not None
    assert "Extraction cancelled" in read_report(result.log_path)
    manifest = json.loads((plan.output_directory / plan.manifest_filename).read_text())
    assert manifest["result"]["tracks"][0]["passes"][0]["read_commands"] == (
        first_read.read_commands + 1
    )

    resumed = resume_job(
        interrupted.plan, drive(), quality, CancellationToken(), lambda _: None
    )
    assert resumed.result.phase == JobPhase.COMPLETED, resumed.result.failure
    assert resumed.result.saved_audio is None
    with wave.open(str(resumed.result.outputs[0].path), "rb") as output:
        assert output.readframes(output.getnframes()) == PCM

    other = tmp_path / "uninterrupted"
    other.mkdir()
    comparison_plan = replace(plan, destination=other)
    comparison = start_job(comparison_plan, drive(faults), CancellationToken())
    assert comparison.phase == JobPhase.FAILED
    uninterrupted = resume_job(
        comparison_plan, drive(), quality, CancellationToken(), lambda _: None
    ).result
    actual = resumed.result.tracks[0].passes[0]
    expected = uninterrupted.tracks[0].passes[0]
    assert actual.read_commands == expected.read_commands == 40
    assert actual.recovery.attempts == expected.recovery.attempts
    assert actual.recovery.requested_sectors == expected.recovery.requested_sectors
    metrics = resumed.result.file_passes[0].measurements
    reference = uninterrupted.file_passes[0].measurements
    assert metrics.requested_sectors == reference.requested_sectors
    assert metrics.baseline_sectors == reference.baseline_sectors
    assert metrics.quality_tenths == reference.quality_tenths == 393


@pytest.mark.parametrize("during_check", (False, True))
def test_cancel_at_last_round_can_finish_without_an_extra_read_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, during_check: bool
) -> None:
    import openaudiocopy.core.extraction.secure.checks as checks_module
    from openaudiocopy.application.recovery.retry import retry_qualities
    from openaudiocopy.core.models.recovery import RecoveryPhase

    source = drive(tuple(ReadFault(i, FaultKind.CORRUPT) for i in range(1, 17, 2)))
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(read_mode=ReadMode.SECURE, secure=LOW),
    )
    previous = start_job(plan, source, CancellationToken())
    assert previous.phase == JobPhase.FAILED
    token = CancellationToken()
    check = checks_module.reconstruct
    interrupt_pending = during_check

    def reconstruction(
        blocks: list[ReadBlock],
        wanted: SampleRange,
        anchor: Anchor | None,
        required: int,
        cancel: CancellationToken,
        *,
        nominal_reads_from: int = 0,
        unplaced_starts: frozenset[int] = frozenset(),
        prepare_candidate: bool = False,
        output_conflicts: tuple[SampleRange, ...] = (),
    ) -> Reconstruction:
        nonlocal interrupt_pending
        if interrupt_pending and len(blocks) == 64:
            interrupt_pending = False
            token.cancel()
            cancel.check()
        return check(
            blocks,
            wanted,
            anchor,
            required,
            cancel,
            nominal_reads_from=nominal_reads_from,
            unplaced_starts=unplaced_starts,
            prepare_candidate=prepare_candidate,
            output_conflicts=output_conflicts,
        )

    monkeypatch.setattr(checks_module, "reconstruct", reconstruction)

    def progress(event: JobProgress) -> None:
        if (
            not during_check
            and event.recovery is not None
            and event.recovery.attempt == 64
        ):
            assert event.recovery.phase == RecoveryPhase.RECOVERED
            token.cancel()

    difficult = drive(tuple(ReadFault(i, FaultKind.CORRUPT) for i in range(1, 33, 2)))
    # Identify the disc from clean reads first; damage begins with the retry
    # session whose exact 64-read boundary this test exercises.
    from contextlib import contextmanager

    open_session = difficult.open
    openings = 0

    @contextmanager
    def open_after_identity(
        media_id: str,
        *,
        cancel: CancellationToken | None = None,
    ) -> Iterator[ReadSession]:
        nonlocal openings
        openings += 1
        faults = difficult._faults
        if openings == 1:
            difficult._faults = {}
        try:
            with open_session(media_id, cancel=cancel) as session:
                yield session
        finally:
            difficult._faults = faults

    monkeypatch.setattr(difficult, "open", open_after_identity)
    interrupted = resume_job(plan, difficult, RecoveryQuality.HIGH, token, progress)
    assert interrupted.result.phase == JobPhase.CANCELLED
    assert retry_qualities(interrupted.plan, interrupted.result) == (
        RecoveryQuality.HIGH,
        RecoveryQuality.EXTENDED,
    )
    assert interrupted.result.saved_audio is not None
    if during_check:
        assert interrupted.result.saved_audio.attempts[0].attempts == 64
        assert not interrupted.result.saved_audio.attempts[0].assessed
    else:
        assert not interrupted.result.saved_audio.attempts
    resumed = resume_job(
        interrupted.plan,
        drive(),
        RecoveryQuality.HIGH,
        CancellationToken(),
        lambda _: None,
    )
    assert resumed.result.phase == JobPhase.COMPLETED, resumed.result.failure
    assert resumed.result.saved_audio is None
    with wave.open(str(resumed.result.outputs[0].path), "rb") as output:
        assert output.readframes(output.getnframes()) == PCM
    # The failed sector uses 64 reads; four clean PCM packets need two each.
    read = resumed.result.tracks[0].passes[0]
    assert read.read_commands == 72
