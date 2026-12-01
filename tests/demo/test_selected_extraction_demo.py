"""Offline virtual albums exercise selection with frozen service expectations."""

from pathlib import Path

import pytest
from support.audio import read_wave
from support.extraction_jobs import run_extraction

from openaudiocopy.application.layout import discover_drive_layout
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.demo.audio import AlbumPcm
from openaudiocopy.demo.catalog import Scenario, album_by_key
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.resources import FetchMode


@pytest.mark.parametrize("mode", [OutputMode.RANGE, OutputMode.INDICES])
def test_quick_album_selection_retains_actual_track_verification(
    tmp_path: Path, mode: OutputMode
) -> None:
    album = album_by_key("quick")
    workspace = open_workspace(tmp_path / "workspace", album, Scenario.CLEAN)
    token = CancellationToken()
    discovered = discover_drive_layout(workspace.drive, token, include_indices=True)
    drive = workspace.drive.with_layout(discovered.layout)
    output = tmp_path / "output"
    output.mkdir()
    plan = make_plan(
        drive.info,
        drive.layout,
        [t.number for t in drive.layout.tracks],
        {},
        output,
        ExtractionSettings(use_accuraterip=True, use_ctdb=True),
        output_mode=mode,
        selection=SampleRange(
            SampleFramePosition(0), SampleFramePosition(drive.layout.lead_out * 588)
        )
        if mode == OutputMode.RANGE
        else None,
    )
    result = run_extraction(
        plan,
        drive,
        token,
        lambda _: None,
        provider=AccurateRipProvider(workspace.resources),
        mode=FetchMode.OFFLINE,
        ctdb_provider=CTDBProvider(workspace.resources),
    )
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert all(
        t.accuraterip.status == VerificationStatus.VERIFIED for t in result.tracks
    )
    assert all(p.status.value == "Verified" for p in result.ctdb)
    source = AlbumPcm(album.layout)
    for file in plan.output.files:
        expected = b"".join(
            source.read(s.source.start, s.source.frames) for s in file.spans
        )
        published = next(
            o for o in result.outputs if o.source_filename == file.filename
        )
        assert read_wave(published.path) == expected
    if mode == OutputMode.INDICES:
        assert any(f.index_number == 2 for f in plan.output.files)
        assert any(f.index_number == 0 for f in plan.output.files)


@pytest.mark.parametrize("key", ["quick", "horizons", "night"])
def test_hidden_audio_range_works_in_each_virtual_album(
    tmp_path: Path, key: str
) -> None:
    album = album_by_key(key)
    workspace = open_workspace(tmp_path / "workspace", album, Scenario.GAP_AUDIO)
    token = CancellationToken()
    discovery = discover_drive_layout(workspace.drive, token)
    drive = workspace.drive.with_layout(discovery.layout)
    output = tmp_path / "output"
    output.mkdir()
    plan = make_plan(
        drive.info,
        drive.layout,
        [],
        {},
        output,
        ExtractionSettings(use_accuraterip=True, use_ctdb=True),
        output_mode=OutputMode.RANGE,
        selection=SampleRange(SampleFramePosition(0), SampleFramePosition(300 * 588)),
    )
    result = run_extraction(
        plan,
        drive,
        token,
        lambda _: None,
        provider=AccurateRipProvider(workspace.resources),
        mode=FetchMode.OFFLINE,
        ctdb_provider=CTDBProvider(workspace.resources),
    )
    assert result.phase == JobPhase.COMPLETED
    pcm = read_wave(result.outputs[0].path)
    assert pcm[: 44100 * 4] == bytes(44100 * 4)
    assert any(pcm[44100 * 4 : 132300 * 4])
    assert pcm[132300 * 4 :] == bytes(44100 * 4)
    assert result.tracks[0].accuraterip.status == VerificationStatus.INCOMPLETE
    assert result.ctdb[0].status == VerificationStatus.INCOMPLETE
