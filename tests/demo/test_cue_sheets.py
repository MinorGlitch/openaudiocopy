"""CUE sheets written by virtual rips, read back independently of the writer.

Each sheet is checked against the audio files beside it and the authored
layout of the virtual disc; see support/cue_sheets.py. The reference sheets in
fixtures/cue_sheets are frozen: a change to them is a change to the format.
"""

from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

import pytest
from support.cue_sheets import (
    FRAMES_PER_SECTOR,
    UTF8_BOM,
    index_failures,
    read_sheet,
    wave_pcm,
)
from support.extraction_jobs import run_extraction

from openaudiocopy.application.hidden_audio import analyze_hidden_audio
from openaudiocopy.application.layout import discover_drive_layout
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.identifiers import cddb_id
from openaudiocopy.core.jobs.model import JobPhase, JobResult
from openaudiocopy.core.layout.requirements import without_undetermined_gaps
from openaudiocopy.core.models.audio import GapPolicy, MissingSamples
from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.core.models.encoding import AudioTags
from openaudiocopy.core.models.output import AlbumMetadata, CueEncoding, OutputMode
from openaudiocopy.core.models.units import SampleFrameOffset
from openaudiocopy.core.planning.plan import (
    ExtractionPlan,
    ExtractionSettings,
    make_plan,
)
from openaudiocopy.demo.catalog import Scenario, album_by_key
from openaudiocopy.demo.workspace import DemoWorkspace, open_workspace
from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.outputs.ansi_text import ansi_code_page, ansi_text
from openaudiocopy.outputs.cue import render_cue

FIXTURES = Path(__file__).with_name("fixtures") / "cue_sheets"

# The four EAC CUE writers, by the gap policy and arrangement that select them.
CUE_TYPES = {
    "noncompliant": (OutputMode.TRACKS, GapPolicy.PREVIOUS),
    "leftout": (OutputMode.TRACKS, GapPolicy.LEAVE_OUT),
    "corrected": (OutputMode.TRACKS, GapPolicy.NEXT),
    "single": (OutputMode.IMAGE, GapPolicy.NEXT),
}

type DriveHook = Callable[[HardwareDrive], HardwareDrive]


@dataclass(frozen=True)
class VirtualSheet:
    workspace: DemoWorkspace
    plan: ExtractionPlan
    result: JobResult

    @property
    def authored(self) -> DiscLayout:
        return self.workspace.backend.layout

    @property
    def directory(self) -> Path:
        assert self.result.directory is not None
        return self.result.directory

    @property
    def cue(self) -> Path:
        (cue,) = self.result.cue_sheets
        return cue


def _drive(
    root: Path, album: str, scenario: Scenario, hook: DriveHook | None
) -> tuple[DemoWorkspace, HardwareDrive]:
    workspace = open_workspace(root / "workspace", album_by_key(album), scenario)
    layout = discover_drive_layout(workspace.drive, CancellationToken()).layout
    drive = workspace.drive.with_layout(layout)
    if hook is not None:
        drive = hook(drive)
    return workspace, drive


def _rip(
    root: Path,
    album: str,
    scenario: Scenario,
    mode: OutputMode,
    policy: GapPolicy,
    *,
    missing: MissingSamples = MissingSamples.PAD_SILENCE,
    create_cue: bool = True,
    hook: DriveHook | None = None,
) -> VirtualSheet:
    workspace, drive = _drive(root, album, scenario, hook)
    assert drive.secure_settings is not None
    output = root / "output"
    output.mkdir()
    settings = ExtractionSettings(
        secure=drive.secure_settings,
        gap_policy=policy,
        read_offset_frames=SampleFrameOffset(scenario.read_correction),
        missing_samples=missing,
        use_accuraterip=False,
    )
    plan = make_plan(
        drive.info,
        drive.layout,
        [track.number for track in drive.layout.tracks],
        {},
        output,
        settings,
        output_mode=mode,
        create_cue=create_cue,
        album=AlbumMetadata("Open Horizons", "The Example Ensemble"),
    )
    result = run_extraction(plan, drive, CancellationToken(), mode=FetchMode.OFFLINE)
    assert result.phase == JobPhase.COMPLETED, result.failure
    return VirtualSheet(workspace, plan, result)


def _reference_plan(root: Path, mode: OutputMode, policy: GapPolicy) -> ExtractionPlan:
    _, drive = _drive(root, "quick", Scenario.CLEAN, None)
    return make_plan(
        drive.info,
        drive.layout,
        [track.number for track in drive.layout.tracks],
        {
            1: "First Light",
            2: "Open Water",
            3: "The Long Way Home",
            4: "Small Hours",
            5: 'Between "Stations"',
            6: "Northern Lights, " + "and a title longer than EAC's eighty bytes " * 2,
        },
        root / "output",
        ExtractionSettings(gap_policy=policy),
        output_mode=mode,
        create_cue=True,
        album=AlbumMetadata("Open Horizons", "The Example Ensemble"),
        performers={2: "A Guest Soloist"},
        composers={3: "A. Composer"},
        tags=AudioTags(
            (
                ("GENRE", "Chamber Music"),
                ("GENRE", "Jazz"),
                ("DATE", "2026-05-01"),
                ("BARCODE", "5901234123457"),
                ("COMMENT", "An album comment for the audio files"),
            )
        ),
        track_tags={1: (("ISRC", "GBABC2600001"),)},
        eac_log_compatibility=True,
    )


@pytest.mark.parametrize("name", CUE_TYPES)
def test_reference_sheet_of_each_cue_type(tmp_path: Path, name: str) -> None:
    mode, policy = CUE_TYPES[name]
    plan = _reference_plan(tmp_path, mode, policy)
    (sheet,) = plan.output.cue_sheets
    expected = (FIXTURES / f"{name}.cue").read_bytes()
    assert render_cue(sheet).encode() == expected

    # The fixture's own reading: EAC's header order and the DISCID of its TOC.
    written = read_sheet(expected)
    assert [line.split()[0:2] for line in written.album_lines[:5]] == [
        ["REM", "GENRE"],
        ["REM", "DATE"],
        ["REM", "DISCID"],
        ["REM", "COMMENT"],
        ["CATALOG", "5901234123457"],
    ]
    assert written.album_lines[2] == f"REM DISCID {cddb_id(plan.layout):08X}"
    assert written.album_lines[5:8] == [
        'PERFORMER "The Example Ensemble"',
        'TITLE "Open Horizons"',
        'REM COMPOSER ""',
    ]


@pytest.mark.parametrize("name", CUE_TYPES)
def test_every_index_names_the_authored_audio(tmp_path: Path, name: str) -> None:
    mode, policy = CUE_TYPES[name]
    rip = _rip(tmp_path, "quick", Scenario.CLEAN, mode, policy)
    assert index_failures(rip.cue, rip.authored, rip.workspace.backend.source) == []
    written = read_sheet(rip.cue.read_bytes())
    assert all((rip.cue.parent / name).is_file() for name, _ in written.files)


@pytest.mark.parametrize("name", CUE_TYPES)
def test_missing_offset_samples_are_filled_when_a_sheet_is_written(
    tmp_path: Path, name: str
) -> None:
    # Track 01 starts at sector 0 and the drive's -47 sample correction asks
    # for samples before it that the drive cannot read.
    mode, policy = CUE_TYPES[name]
    rip = _rip(
        tmp_path,
        "zero",
        Scenario.LEAD_IN_UNREADABLE,
        mode,
        policy,
        missing=MissingSamples.OMIT,
    )
    assert rip.plan.effective_missing_samples == MissingSamples.PAD_SILENCE
    for file in rip.plan.output.files:
        pcm = wave_pcm(rip.directory / file.filename)
        assert len(pcm) == file.frames * 4
    first = wave_pcm(rip.directory / rip.plan.output.files[0].filename)
    assert first[: 47 * 4] == bytes(47 * 4)
    assert index_failures(rip.cue, rip.authored, rip.workspace.backend.source) == []
    assert any("filled with silence" in warning for warning in rip.result.warnings)


def test_track_files_without_a_sheet_still_leave_missing_samples_out(
    tmp_path: Path,
) -> None:
    rip = _rip(
        tmp_path,
        "zero",
        Scenario.LEAD_IN_UNREADABLE,
        OutputMode.TRACKS,
        GapPolicy.PREVIOUS,
        missing=MissingSamples.OMIT,
        create_cue=False,
    )
    first = rip.plan.output.files[0]
    pcm = wave_pcm(rip.directory / first.filename)
    assert len(pcm) == (first.frames - 47) * 4
    assert rip.result.cue_sheets == ()


def _hidden_audio(drive: HardwareDrive) -> HardwareDrive:
    analysed = analyze_hidden_audio(drive, CancellationToken()).drive
    assert isinstance(analysed, HardwareDrive)
    return analysed


@pytest.mark.parametrize("name", CUE_TYPES)
def test_hidden_audio_before_sector_zero(tmp_path: Path, name: str) -> None:
    mode, policy = CUE_TYPES[name]
    rip = _rip(
        tmp_path, "quick", Scenario.HTOA_NEGATIVE, mode, policy, hook=_hidden_audio
    )
    first = rip.plan.layout.tracks[0]
    assert (first.pregap_start, first.start) == (-150, 300)
    assert index_failures(rip.cue, rip.authored, rip.workspace.backend.source) == []

    written = read_sheet(rip.cue.read_bytes())
    text = rip.cue.read_text()
    if policy in (GapPolicy.PREVIOUS, GapPolicy.LEAVE_OUT):
        # EAC's first PREGAP counts from sector 0: 300 sectors, not 450.
        assert written.pregaps[1] == 300
        assert "the 150 pregap sectors before sector 0 are omitted" in text
    else:
        assert 1 not in written.pregaps
        assert written.indices[:2] == [
            replace(written.indices[0], number=0, sectors=0),
            replace(written.indices[0], number=1, sectors=450),
        ]


@pytest.mark.parametrize("name", ["corrected", "single"])
def test_partly_discovered_first_pregap_is_named(tmp_path: Path, name: str) -> None:
    mode, policy = CUE_TYPES[name]
    rip = _rip(
        tmp_path, "quick", Scenario.HTOA_PARTIAL, mode, policy, hook=_hidden_audio
    )
    assert rip.plan.layout.tracks[0].pregap_start == -75
    written = read_sheet(rip.cue.read_bytes())
    assert (
        'REM WARNING "Track 01: the first pregap could be confirmed only from '
        'sector -75; the 75 sectors before it, from sector -150, are not included"'
    ) in written.album_lines


def _failed_first_gap(drive: HardwareDrive) -> HardwareDrive:
    """Gap detection that found nothing for track 01, then settled as a rip does."""
    layout = drive.layout
    first = layout.tracks[0]
    unknown = replace(
        first,
        pregap_known=False,
        indices=tuple(index for index in first.indices if index.number != 0),
    )
    layout = replace(layout, tracks=(unknown, *layout.tracks[1:]))
    return drive.with_layout(without_undetermined_gaps(layout, (1,)))


@pytest.mark.parametrize("name", CUE_TYPES)
def test_failed_gap_detection_keeps_the_first_pregap(tmp_path: Path, name: str) -> None:
    mode, policy = CUE_TYPES[name]
    rip = _rip(tmp_path, "quick", Scenario.CLEAN, mode, policy, hook=_failed_first_gap)
    first = rip.plan.layout.tracks[0]
    assert first.pregap_start == 0 and first.start == 300 and not first.gap_assumed
    assert index_failures(rip.cue, rip.authored, rip.workspace.backend.source) == []

    written = read_sheet(rip.cue.read_bytes())
    if policy in (GapPolicy.PREVIOUS, GapPolicy.LEAVE_OUT):
        assert written.pregaps[1] == 300
    else:
        image = rip.plan.output.files[0]
        assert image.spans[0].source.start == 0
        assert written.indices[:2] == [
            replace(written.indices[0], number=0, sectors=0),
            replace(written.indices[0], number=1, sectors=300),
        ]


@pytest.mark.parametrize("encoding", list(CueEncoding))
def test_text_encoding_of_a_virtual_rip(tmp_path: Path, encoding: CueEncoding) -> None:
    workspace, drive = _drive(tmp_path, "quick", Scenario.CLEAN, None)
    assert drive.secure_settings is not None
    plan = make_plan(
        drive.info,
        drive.layout,
        [track.number for track in drive.layout.tracks],
        {1: "Café", 2: "Łódź"},
        tmp_path / "output",
        ExtractionSettings(secure=drive.secure_settings, use_accuraterip=False),
        create_cue=True,
        cue_encoding=encoding,
        album=AlbumMetadata("Open Horizons", "The Example Ensemble"),
    )
    result = run_extraction(plan, drive, CancellationToken())
    assert result.phase == JobPhase.COMPLETED, result.failure
    (cue,) = result.cue_sheets
    data = cue.read_bytes()
    assert data.startswith(UTF8_BOM) == (encoding == CueEncoding.UTF8_BOM)
    if encoding == CueEncoding.ANSI:
        # ".ód." elsewhere; Windows maps some characters to similar ones and
        # writes "Lódz" in Windows-1252.
        code_page = ansi_code_page()
        stored = ansi_text("Łódź", code_page)
        assert stored != "Łódź"
        written = read_sheet(data, f"cp{code_page}")
        assert 'TITLE "Café"' in written.track_lines[1]
        assert f'TITLE "{stored}"' in written.track_lines[2]
        assert any("cannot represent" in line for line in written.album_lines)
        # A file name that lost characters no longer names its file.
        assert (f"02 {stored}.wav", "WAVE") in written.files
        assert not (cue.parent / f"02 {stored}.wav").exists()
    else:
        written = read_sheet(data)
        assert ("02 Łódź.wav", "WAVE") in written.files
        assert all((cue.parent / name).is_file() for name, _ in written.files)
    assert workspace.backend.layout.tracks[0].start * FRAMES_PER_SECTOR > 0
