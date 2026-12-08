"""The header and TOC compared byte for byte with a captured EAC log.

The capture (fixtures/log_checksum/eac-single.utf16) was written by EAC V1.0
beta 3. Its header and TOC lines have the form EAC 1.8 still writes. The run's
facts are supplied as model values here, never read back from the capture.
Lines that OpenAudioCopy deliberately does not reproduce are named below.
"""

import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from openaudiocopy.core.jobs.model import JobPhase, JobResult, RunDetails
from openaudiocopy.core.models.audio import GapPolicy, MissingSamples
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, DriveInfo
from openaudiocopy.core.models.encoding import EncoderConfiguration, OutputPreset
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.output import AlbumMetadata, OutputMode
from openaudiocopy.core.models.recovery import ReadMode, SecureSettings
from openaudiocopy.core.models.units import SampleFrameOffset, SectorAddress
from openaudiocopy.core.planning.plan import ExtractionSettings
from openaudiocopy.outputs.logfile import BOM
from openaudiocopy.outputs.report import result_text

CAPTURE = Path(__file__).with_name("fixtures") / "log_checksum" / "eac-single.utf16"

# The capture's TOC: track starts and the disc's lead-out, in sectors.
STARTS = (
    0,
    19207,
    34310,
    55745,
    78710,
    94665,
    112905,
    135730,
    156987,
    175035,
    194545,
    213515,
)
LEAD_OUT = 237095

FLAC = r"F:\Program Files\Exact Audio Copy\Flac\flac.exe"
OPTIONS = (
    '-8 -V -T "ARTIST=%artist%" -T "TITLE=%title%" -T "ALBUM=%albumtitle%" '
    '-T "DATE=%year%" -T "TRACKNUMBER=%tracknr%" -T "GENRE=%genre%" '
    '-T "PERFORMER=%albuminterpret%" -T "COMPOSER=%composer%" '
    '%haslyrics%--tag-from-file=LYRICS="%lyricsfile%"%haslyrics% '
    '-T "ALBUMARTIST=%albumartist%" -T "DISCNUMBER=%cdnumber%" '
    '-T "TOTALDISCS=%totalcds%" -T "TOTALTRACKS=%numtracks%" '
    '-T "COMMENT=%comment%" %source% -o %dest%'
)


@pytest.fixture
def utc(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def _captured_lines() -> list[str]:
    data = CAPTURE.read_bytes()
    assert data.startswith(BOM)
    return data[len(BOM) :].decode("utf-16-le").split("\r\n")


def _layout() -> DiscLayout:
    ends = (*STARTS[1:], LEAD_OUT)
    tracks = tuple(
        DiscTrack(number, SectorAddress(start), SectorAddress(end))
        for number, (start, end) in enumerate(zip(STARTS, ends, strict=True), 1)
    )
    return DiscLayout("eac-single", tracks, SectorAddress(LEAD_OUT))


def _captured_run() -> JobResult:
    """The capture's settings and output description as OpenAudioCopy facts."""
    drive = DriveInfo(
        "capture-drive",
        "HL-DT-STBD-RE  BH10LS30",
        virtual=False,
        supports_cache_bypass=True,
        supports_fresh_reads=True,
    )
    preset = OutputPreset(executable=FLAC)
    settings = ExtractionSettings(
        read_offset_frames=SampleFrameOffset(667),
        gap_policy=GapPolicy.PREVIOUS,
        missing_samples=MissingSamples.PAD_SILENCE,
        read_mode=ReadMode.SECURE,
        secure=SecureSettings(align_reads=False, bypass_cache=True, use_c2=False),
    )
    details = RunDetails(
        version="0.1.0",
        started_at="2012-09-12T11:40:00+00:00",
        finished_at="2012-09-12T11:48:00+00:00",
        drive=drive,
        layout=_layout(),
        settings=settings,
        album=AlbumMetadata(title="Abricotine", performer="Eiffel"),
        output_mode=OutputMode.TRACKS,
        presets=(preset,),
        encoder_configurations=(
            EncoderConfiguration(
                preset=preset.identifier,
                executable=FLAC,
                version="",
                options=tuple(OPTIONS.split(" ")),
            ),
        ),
        report_checksum=False,
        private_report_paths=False,
        eac_log_compatibility=True,
    )
    return JobResult(
        job_id="capture",
        phase=JobPhase.COMPLETED,
        virtual_source=False,
        tracks=(),
        directory=None,
        operation=ExtractionOperation.TEST_COPY,
        details=details,
    )


def _header(lines: list[str]) -> list[str]:
    """The lines up to and including the two blank lines after the TOC."""
    rows = lines.index("TOC of the extracted CD") + 4 + len(STARTS)
    return lines[: rows + 2]


@pytest.mark.skipif(
    not hasattr(time, "tzset"), reason="the captured log needs the zone set to UTC"
)
@pytest.mark.usefixtures("utc")
def test_header_and_toc_lines_match_the_captured_log_byte_for_byte() -> None:
    captured = _header(_captured_lines())
    written = _header(result_text(_captured_run()).split("\n"))

    # Deliberate differences: the program version, the drive's Windows SCSI
    # address, the interface OpenAudioCopy actually used, and EAC's bitrate
    # and quality lines, which describe EAC's own encoder table.
    assert captured[0] == "Exact Audio Copy V1.0 beta 3 from 29. August 2011"
    assert written[0] == "Exact Audio Copy V1.8 from 15. July 2024"
    assert captured[6] == written[6] + "   Adapter: 1  ID: 0"
    interface = "Used interface                              : "
    assert captured[18] == interface + "Native Win32 interface for Win NT & 2000"
    assert written[18] == interface + "OpenAudioCopy hardware adapter"
    omitted = [
        "Selected bitrate                : 1024 kBit/s",
        "Quality                         : High",
    ]
    assert captured[22:24] == omitted
    expected = [
        line for index, line in enumerate(captured) if index not in (0, 6, 18, 22, 23)
    ]
    actual = [line for index, line in enumerate(written) if index not in (0, 6, 18)]

    assert [line.encode("utf-16-le") for line in actual] == [
        line.encode("utf-16-le") for line in expected
    ]


def test_toc_rows_keep_eac_trailing_spaces() -> None:
    captured = _captured_lines()
    start = captured.index("TOC of the extracted CD")
    written = result_text(_captured_run()).split("\n")
    first = written.index("TOC of the extracted CD")

    assert written[first + 2] == captured[start + 2]
    assert written[first + 2].endswith("End sector ")
    assert all(
        row.endswith("   ") and not row.endswith("    ")
        for row in written[first + 4 : first + 4 + len(STARTS)]
    )
    assert (
        written[first + 4 : first + 4 + len(STARTS)]
        == captured[start + 4 : start + 4 + len(STARTS)]
    )
