"""Test success includes file processing, while original read results survives."""

import struct
import wave
import zlib
from pathlib import Path

import pytest
from support.builders import disc_layout
from support.extraction_jobs import run_extraction, saved_manifest
from support.indexed_disc import indexed_drive
from support.silence_trimming import trim_drive

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import (
    JobPhase,
    JobProgress,
    PassComparison,
    PassStatus,
)
from openaudiocopy.core.jobs.reading import DiscardAudio
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.catalog import CatalogSettings
from openaudiocopy.core.models.normalization import NormalizationSettings
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.units import SectorCount
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive
from openaudiocopy.outputs.logfile import read_report
from openaudiocopy.outputs.report import result_text

NATIVE_SECTION = "\n---- OpenAudioCopy\n"


@pytest.mark.parametrize("mode", [OutputMode.TRACKS, OutputMode.CATALOG])
@pytest.mark.parametrize(
    ("trim", "normalize"), [(True, False), (False, True), (True, True)]
)
@pytest.mark.parametrize("outcome", ["complete", "cancel", "fail"])
def test_test_log_requires_completed_processing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: OutputMode,
    trim: bool,
    normalize: bool,
    outcome: str,
) -> None:
    drive = trim_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False),
        operation=ExtractionOperation.TEST,
        output_mode=mode,
        catalog=CatalogSettings(0, 15, 1, 2) if mode == OutputMode.CATALOG else None,
        trim_silence=trim,
        normalization=NormalizationSettings(enabled=normalize),
    )
    cancel = CancellationToken()

    def progress(event: JobProgress) -> None:
        if outcome == "cancel" and event.phase in (
            JobPhase.TRIMMING,
            JobPhase.PROCESSING,
        ):
            cancel.cancel()

    if outcome == "fail":

        def fail_processed_output(self: DiscardAudio, pcm: bytes) -> int:
            raise OSError("Processed test output failed")

        monkeypatch.setattr(DiscardAudio, "write", fail_processed_output)

    result = run_extraction(plan, drive, cancel, progress)

    read = result.tracks[0].passes[0]
    assert read.status == PassStatus.COMPLETE and read.digest is not None
    assert not result.outputs
    assert result.log_path is not None
    body, native = read_report(result.log_path).split(NATIVE_SECTION, 1)
    section = body.split("\nTrack  1\n", 1)[1]
    section = section.split("\nEnd of status report", 1)[0]
    # EAC labels test-only items like copies; there is no "Test OK".
    assert "Test OK" not in body and "Test aborted" not in body

    if outcome == "complete":
        assert result.phase == JobPhase.COMPLETED
        assert result.file_passes[0].status == PassStatus.COMPLETE
        assert "     Copy OK\n" in section
        assert "     Test CRC " in section
        if trim or mode == OutputMode.CATALOG:
            assert f"     Source Test CRC {read.digest.crc32}\n" in native
        else:
            assert f"     Test CRC {read.digest.crc32}\n" in section
    else:
        phase = JobPhase.CANCELLED if outcome == "cancel" else JobPhase.FAILED
        status = PassStatus.CANCELLED if outcome == "cancel" else PassStatus.FAILED
        assert result.phase == phase
        assert result.file_passes[0].status == status
        assert result.file_passes[0].digest is None
        assert "     Copy OK\n" not in section
        assert "     Copy aborted\n" in section
        assert "There were errors" in section

        # The completed read keeps its checksum in the manifest.
        saved = saved_manifest(result)["result"]["tracks"][0]["passes"][0]
        assert saved["digest"]["crc32"] == read.digest.crc32


def test_later_processing_cancellation_keeps_completed_track_success(
    tmp_path: Path,
) -> None:
    drive = indexed_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False),
        operation=ExtractionOperation.TEST,
        trim_silence=True,
    )
    cancel = CancellationToken()

    def progress(event: JobProgress) -> None:
        if event.phase == JobPhase.TRIMMING and event.track_number == 2:
            cancel.cancel()

    result = run_extraction(plan, drive, cancel, progress)

    assert result.phase == JobPhase.CANCELLED
    assert result.log_path is not None
    body, native = read_report(result.log_path).split(NATIVE_SECTION, 1)
    first, second = body.split("\nTrack  1\n", 1)[1].split("\nTrack  2\n", 1)
    assert "     Copy OK\n" in first
    assert "     Copy OK\n" not in second
    assert "     Copy aborted\n" in second
    assert "There were errors" in second
    assert "Extraction cancelled" in native


SILENT_SECTOR = bytes(2352)


RETAINED = (
    struct.pack("<hh", 10000, -5000) * (3 * 588)
    + SILENT_SECTOR
    + struct.pack("<hh", 8000, -4000) * (2 * 588)
)


SOURCE = SILENT_SECTOR * 2 + RETAINED + SILENT_SECTOR * 2


def truncate_ratio(numerator: int, denominator: int) -> int:
    magnitude = abs(numerator) // denominator
    return -magnitude if numerator < 0 else magnitude


def expected_output() -> bytes:
    """Two separately truncated fades, then gain based on pre-fade peak."""
    frames = len(RETAINED) // 4
    result = bytearray()
    gain_numerator = 98 * 32767 // 100
    for frame, stereo in enumerate(struct.iter_unpack("<hh", RETAINED)):
        rendered = []
        for sample in stereo:
            sample = truncate_ratio(sample * (frames - frame), 44100)
            sample = truncate_ratio(sample * frame, 44100)
            sample = truncate_ratio(sample * gain_numerator, 10000)
            rendered.append(min(32767, max(-32768, sample)))
        result.extend(struct.pack("<hh", *rendered))
    return bytes(result)


def crc(pcm: bytes) -> str:
    return f"{zlib.crc32(pcm):08X}"


@pytest.mark.parametrize("block", [1, 7])
def test_combined_catalog_trim_normalization_logs_retained_read_values(
    tmp_path: Path,
    block: int,
) -> None:
    sectors = len(SOURCE) // 2352
    drive = VirtualDrive(
        disc_layout("combined-log-reference", 0, sectors),
        MemoryPcm(SOURCE),
    )
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False, read_sectors=SectorCount(block)),
        output_mode=OutputMode.CATALOG,
        operation=ExtractionOperation.TEST_COPY,
        catalog=CatalogSettings(
            start_seconds=0,
            length_seconds=15,
            fade_in_seconds=1,
            fade_out_seconds=1,
        ),
        trim_silence=True,
        normalization=NormalizationSettings(enabled=True),
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()

    expected = expected_output()
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.tracks[0].comparison == PassComparison.MATCH
    with wave.open(str(result.outputs[0].path), "rb") as audio:
        assert audio.readframes(audio.getnframes()) == expected
    assert len({crc(SOURCE), crc(RETAINED), crc(expected)}) == 3
    assert max(abs(word[0]) for word in struct.iter_unpack("<h", expected)) < 10000

    text = result_text(result)
    lines = text.splitlines()
    body = text.split(NATIVE_SECTION, 1)[0].splitlines()
    assert "     Peak level 30.5 %" in body
    for kind in ReadPass:
        assert f"     {kind.value} CRC {crc(RETAINED)}" in body
        # Source and output CRCs are OpenAudioCopy's own facts.
        assert f"     Source {kind.value} CRC {crc(SOURCE)}" not in body
        assert f"     Source {kind.value} CRC {crc(SOURCE)}" in lines
        assert f"     Output {kind.value} CRC {crc(expected)}" in lines
        assert f"     {kind.value} CRC {crc(expected)}" not in lines
        assert f"     {kind.value} CRC {crc(SOURCE)}" not in lines
        assert (
            f"     {kind.value}: Removed 2 leading and 2 trailing silent sectors"
            in lines
        )
    assert lines.count("     Copy OK") == 1
    assert "All tracks accurately ripped" not in text
    assert text.index("     Peak level ") < text.index("     Test CRC ")
    assert text.index("     Test CRC ") < text.index("     Copy CRC ")
    assert text.index("     Copy OK") < text.index("No errors occurred")


def test_scalar_reference_has_stable_independent_checksums() -> None:
    """Freeze fixture checksums independently of the production implementation."""
    assert crc(SOURCE) == "C056E892"
    assert crc(RETAINED) == "E31F66AB"
    assert crc(expected_output()) == "796121A8"
