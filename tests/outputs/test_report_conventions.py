"""EAC presentation gates and honest outcomes through the virtual reading path."""

from dataclasses import replace
from pathlib import Path

import pytest
from support.builders import plan_for
from support.eac_log import reference_job
from support.extraction_jobs import run_extraction
from support.indexed_disc import indexed_drive, interval

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.jobs.model import JobPhase, PassComparison
from openaudiocopy.core.models.audio import GapPolicy, MissingSamples
from openaudiocopy.core.models.catalog import CatalogSettings
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.recovery import ReadMode
from openaudiocopy.core.models.units import (
    SampleFrameOffset,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.core.verification.ctdb.model import (
    CTDBPassResult,
    CTDBTrackDifference,
    CTDBTrackResult,
)
from openaudiocopy.devices.virtual import _VirtualSession
from openaudiocopy.outputs.logfile import read_report, save_report
from openaudiocopy.outputs.report import result_text
from openaudiocopy.outputs.report_ctdb import ctdb_lines
from openaudiocopy.outputs.report_files import album_log_output
from openaudiocopy.outputs.report_header import header_lines, pregap_time
from openaudiocopy.outputs.report_native import NativeNotes

NATIVE_SECTION = "\n---- OpenAudioCopy\n"

# Every operation with track files, then each other arrangement once, alternating
# between a test-only operation, which writes no audio, and operations that do.
OPERATIONS_AND_ARRANGEMENTS = (
    *((operation, OutputMode.TRACKS) for operation in ExtractionOperation),
    (ExtractionOperation.COPY, OutputMode.IMAGE),
    (ExtractionOperation.TEST, OutputMode.RANGE),
    (ExtractionOperation.TEST_COPY, OutputMode.INDICES),
    (ExtractionOperation.TEST, OutputMode.CATALOG),
)


@pytest.mark.parametrize(("operation", "mode"), OPERATIONS_AND_ARRANGEMENTS)
def test_optional_autosave_keeps_manual_report_and_manifest(
    tmp_path: Path, mode: OutputMode, operation: ExtractionOperation
) -> None:
    drive = indexed_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False, use_ctdb=False),
        output_mode=mode,
        operation=operation,
        selection=interval(0, 12) if mode == OutputMode.RANGE else None,
        catalog=CatalogSettings(0, 1, 0, 0) if mode == OutputMode.CATALOG else None,
        write_report=False,
        report_frames=True,
    )
    result = run_extraction(plan, drive, CancellationToken())

    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.log_path is None
    assert not tuple(tmp_path.rglob("*.log"))
    assert result.directory is not None
    assert (result.directory / plan.manifest_filename).is_file()
    assert result.details is not None and result.details.report_frames

    text = result_text(result)
    assert "AccurateRip: Not run" not in text
    assert "Status: Completed" not in text
    assert "No errors occurred" in text
    assert "==== Log checksum " in text
    path = tmp_path / "manual.log"
    save_report(path, text, overwrite=False)
    assert read_report(path) == text


@pytest.mark.parametrize(("operation", "mode"), OPERATIONS_AND_ARRANGEMENTS)
def test_settings_sections_follow_operation_and_read_mode(
    mode: OutputMode, operation: ExtractionOperation
) -> None:
    result = reference_job(mode, operation)
    assert result.details is not None
    for read_mode in ReadMode:
        job = replace(
            result,
            details=replace(
                result.details,
                settings=replace(result.details.settings, read_mode=read_mode),
            ),
        )
        assert job.details is not None
        preset = album_log_output(job.details)
        text = "\n".join(header_lines(job, preset, NativeNotes()))
        for field in ("Utilize accurate stream", "Defeat audio cache", "C2 pointers"):
            assert (field in text) == (read_mode == ReadMode.SECURE)
        assert ("Gap handling" in text) == (
            mode in (OutputMode.TRACKS, OutputMode.CATALOG)
        )
        assert ("Used output format" in text) == operation.writes_audio
        assert ("Sample format" in text) == operation.writes_audio


@pytest.mark.parametrize(
    "sectors,frames,expected",
    [
        (153, True, " 0:00:02.03"),
        (153, False, " 0:00:02.04"),
        (270074, True, " 1:00:00.74"),
        (270074, False, " 1:00:00.98"),
        (-75, False, "-0:00:01.00"),
    ],
)
def test_pregap_time_uses_selected_units(
    sectors: int, frames: bool, expected: str
) -> None:
    # EAC writes a sign character, a space for a pre-gap that is not negative.
    assert pregap_time(sectors, frames=frames) == expected


def test_known_zero_first_pregap_is_reported() -> None:
    job = reference_job(OutputMode.TRACKS, ExtractionOperation.COPY)
    assert job.details is not None
    track = replace(job.details.layout.tracks[0], pregap_known=True)
    job = replace(
        job,
        details=replace(
            job.details, layout=replace(job.details.layout, tracks=(track,))
        ),
    )
    # EAC counts the two seconds before the program area in the first pre-gap.
    assert "Pre-gap length  0:00:02.00\n" in result_text(job)
    assert job.details is not None
    unknown = replace(track, pregap_known=False)
    job = replace(
        job,
        details=replace(
            job.details, layout=replace(job.details.layout, tracks=(unknown,))
        ),
    )
    assert "Pre-gap length" not in result_text(job)


def test_padding_does_not_invent_a_read_failure_or_hide_disagreement(
    tmp_path: Path,
) -> None:
    drive = indexed_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(
            use_accuraterip=False,
            use_ctdb=False,
            gap_policy=GapPolicy.NEXT,
            read_offset_frames=SampleFrameOffset(-47),
            missing_samples=MissingSamples.PAD_SILENCE,
        ),
        operation=ExtractionOperation.TEST_COPY,
    )
    result = run_extraction(plan, drive, CancellationToken())
    assert result.phase == JobPhase.COMPLETED, result.failure
    track = result.tracks[0]
    assert track.comparison == PassComparison.INCOMPLETE
    text = result_text(result)
    body, native = text.split(NATIVE_SECTION)
    assert "source coverage is incomplete" in native
    assert "source coverage is incomplete" not in body
    assert "No errors occurred" in body

    # As in EAC, a Test/Copy disagreement is shown but is not an error.
    test, copy = track.passes
    assert copy.digest is not None
    copy = replace(copy, digest=replace(copy.digest, crc32="DEADBEEF"))
    inconsistent = replace(
        result,
        tracks=(
            replace(track, passes=(test, copy), comparison=PassComparison.MISMATCH),
            *result.tracks[1:],
        ),
    )
    body, native = result_text(inconsistent).split(NATIVE_SECTION)
    assert "     Copy CRC DEADBEEF" in body
    assert "No errors occurred" in body
    assert "Test and copy results do not match" in native


@pytest.mark.parametrize(
    "fault,lines",
    [
        ("short", ("     Missing samples", "     Copy finished")),
        ("long", ("     Too many samples", "     Copy finished")),
        ("address", ("     Timing problem 0:00:00", "", "     Copy aborted")),
    ],
)
def test_read_contract_errors_keep_specific_log_labels(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fault: str,
    lines: tuple[str, ...],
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
        if fault == "address":
            return replace(block, start=SectorAddress(start + 1))
        pcm = block.pcm[:-4] if fault == "short" else block.pcm + b"\0" * 4
        return replace(block, pcm=pcm)

    monkeypatch.setattr(_VirtualSession, "read", read)
    drive = indexed_drive()
    plan = plan_for(drive, [1], tmp_path)
    result = run_extraction(plan, drive, CancellationToken())

    # The error is reported in the track's block; the job itself completes.
    assert result.phase == JobPhase.COMPLETED
    assert result.failure is None
    assert not result.outputs
    body = result_text(result).split(NATIVE_SECTION)[0]
    assert "\n" + "\n".join(lines) + "\n" in body
    assert "There were errors" in body
    assert "Copy OK" not in body


def test_disabled_autosave_does_not_collide_with_an_existing_range_log(
    tmp_path: Path,
) -> None:
    drive = indexed_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        output_mode=OutputMode.RANGE,
        selection=interval(0, 12),
        write_report=False,
    )
    existing = tmp_path / f"{plan.range_name}.log"
    existing.write_bytes(b"Existing independent report")

    result = run_extraction(plan, drive, CancellationToken())

    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.log_path is None
    assert existing.read_bytes() == b"Existing independent report"


def test_ctdb_truncated_alternatives_are_explicit() -> None:
    from openaudiocopy.core.models.operation import ReadPass

    differences = tuple(
        CTDBTrackDifference(
            entry_id=number,
            confidence=1,
            offset_frames=0,
            affected_samples=number + 1,
            regions=(),
            recovery_sha256="0" * 64,
        )
        for number in range(100)
    )
    result = CTDBPassResult(
        kind=ReadPass.COPY,
        status=VerificationStatus.MISMATCH,
        detail="",
        database_entries=100,
        total_confidence=100,
        tracks=(
            CTDBTrackResult(
                number=1,
                status=VerificationStatus.MISMATCH,
                differences=differences,
            ),
        ),
    )

    lines = ctdb_lines((result,), compatible=False)
    line = next(line for line in lines if " | (" in line)

    assert line.endswith("...")
    assert len(line.split(" | ", 1)[1]) == 1027
    assert len(result.tracks[0].differences) == 100
