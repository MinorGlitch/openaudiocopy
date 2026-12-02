"""Whole-image read CRCs are distinct from each track's verification results."""

import struct
import zlib
from pathlib import Path

import pytest
from support.extraction_jobs import run_extraction, saved_manifest
from support.outputs import image_drive

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, PassStatus
from openaudiocopy.core.models.disc import DiscLayout, DiscSession, DiscTrack
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import FaultKind, MemoryPcm, ReadFault, VirtualDrive
from openaudiocopy.outputs.logfile import read_report
from openaudiocopy.outputs.report import result_text


def pcm(sectors: int) -> bytes:
    return b"".join(struct.pack("<I", i + 1) for i in range(sectors * 588))


def crc(data: bytes) -> str:
    return f"{zlib.crc32(data):08X}"


@pytest.mark.parametrize("operation", list(ExtractionOperation))
@pytest.mark.parametrize("block", [1, 7])
def test_range_report_uses_whole_image_crc(
    tmp_path: Path,
    operation: ExtractionOperation,
    block: int,
) -> None:
    drive = image_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False, read_sectors=SectorCount(block)),
        output_mode=OutputMode.IMAGE,
        operation=operation,
    )
    result = run_extraction(plan, drive, CancellationToken())
    assert result.phase == JobPhase.COMPLETED
    expected = crc(pcm(28))
    assert expected == "8A23B869"
    assert len(result.file_passes) == len(operation.passes)
    text = result_text(result)
    assert text.count("Range status and errors") == 1
    assert text.count("Selected range") == 1
    assert text.count("     Filename ") == 1
    assert "AccurateRip summary" not in text  # Verification is disabled for this run.
    for kind in ReadPass:
        label = f"{kind.value} CRC "
        assert text.count(label) == int(kind in operation.passes)
        if kind in operation.passes:
            assert label + expected in text
    # Image spans attach the second track's INDEX 00 at sector 13 to that track.
    track_crcs = (crc(pcm(28)[: 13 * 2352]), crc(pcm(28)[13 * 2352 :]))
    assert all(value not in text for value in track_crcs)
    for read in result.file_passes:
        assert read.status == PassStatus.COMPLETE
        assert read.digest is not None and read.digest.crc32 == expected
    if operation.writes_audio:
        assert result.outputs[0].digest == result.file_passes[-1].digest
        assert "Copy OK" in text
    else:
        # EAC labels a test-only item like a copy.
        assert "     Copy OK" in text and "Test OK" not in text
        assert not result.outputs
    assert result.log_path is not None and read_report(result.log_path) == text
    manifest = saved_manifest(plan)
    assert manifest["result"]["file_passes"][0]["digest"]["crc32"] == expected
    assert (
        manifest["result"]["tracks"][0]["passes"][0]["digest"]["crc32"] == track_crcs[0]
    )


def test_encoded_image_logs_its_actual_filename_and_whole_image_crcs(
    tmp_path: Path,
) -> None:
    drive = image_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False),
        output_mode=OutputMode.IMAGE,
        operation=ExtractionOperation.TEST_COPY,
        encodings=(OutputPreset(),),
    )
    result = run_extraction(plan, drive, CancellationToken())
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert len(result.outputs) == 1 and result.outputs[0].path.suffix == ".flac"
    text = result_text(result)
    assert result.directory is not None
    filename = result.outputs[0].path.relative_to(result.directory).as_posix()
    assert text.count(f"Filename {filename}") == 1
    assert "Test CRC 8A23B869" in text and "Copy CRC 8A23B869" in text


def test_image_output_failure_preserves_read_crcs_and_reports_write_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(**_kwargs: object) -> None:
        raise OSError("Image publication failed")

    monkeypatch.setattr("openaudiocopy.core.jobs.runner.publish_wave", fail)
    drive = image_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False),
        output_mode=OutputMode.IMAGE,
        operation=ExtractionOperation.TEST_COPY,
    )
    result = run_extraction(plan, drive, CancellationToken())
    text = result_text(result)
    body, _, native = text.partition("\n---- OpenAudioCopy\n")

    # As in EAC, a file write error is reported in the item, which keeps its
    # status, and the summary says there were errors.
    assert result.phase == JobPhase.COMPLETED and not result.outputs
    assert result.output_errors
    assert "Test CRC 8A23B869" in body and "Copy CRC 8A23B869" in body
    assert "     File write error\n" in body
    assert "     Copy OK\n" in body
    assert "There were errors" in body
    assert "Output not published" in native
    assert "Image publication failed" in native
    assert saved_manifest(plan)["result"]["output_errors"]


def test_partial_image_read_never_reports_a_complete_range_crc(tmp_path: Path) -> None:
    base = image_drive()
    drive = VirtualDrive(
        base.layout, MemoryPcm(pcm(28)), faults=(ReadFault(2, FaultKind.READ_ERROR),)
    )
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False, read_sectors=SectorCount(1)),
        output_mode=OutputMode.IMAGE,
    )
    result = run_extraction(plan, drive, CancellationToken())
    text = result_text(result)
    assert result.phase == JobPhase.FAILED
    assert result.file_passes[0].status == PassStatus.FAILED
    assert result.file_passes[0].digest is None
    assert "Copy pass: Failed" in text
    assert "Copy CRC" not in text and "Copy OK" not in text


def test_multiple_images_have_separate_range_crcs(tmp_path: Path) -> None:
    layout = DiscLayout(
        "two-audio-sessions",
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
    data = pcm(16)
    drive = VirtualDrive(layout, MemoryPcm(data))
    plan = make_plan(
        drive.info,
        layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False),
        output_mode=OutputMode.IMAGE,
        operation=ExtractionOperation.TEST_COPY,
    )
    result = run_extraction(plan, drive, CancellationToken())
    assert result.phase == JobPhase.COMPLETED
    text = result_text(result)
    assert text.count("Selected range") == 2
    assert text.count("Filename ") == 2
    for payload in (data[: 4 * 2352], data[12 * 2352 :]):
        assert f"Test CRC {crc(payload)}" in text
        assert f"Copy CRC {crc(payload)}" in text
