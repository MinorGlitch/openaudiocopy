"""Read-result fields retain their declared scope across combined processing.

The scalar PCM reference is independent of the production processing functions.
See docs/EXTRACTION_LOGS.md for the source and output checksum fields.
"""

import struct
import wave
import zlib
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, PassComparison
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.catalog import CatalogSettings
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.normalization import NormalizationSettings
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive
from openaudiocopy.outputs.report import result_text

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
        DiscLayout(
            "combined-log-reference",
            (DiscTrack(1, SectorAddress(0), SectorAddress(sectors)),),
            SectorAddress(sectors),
        ),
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
    assert "     Peak level 30.5 %" in lines
    for kind in ReadPass:
        assert f"     {kind.value} CRC {crc(RETAINED)}" in lines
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
