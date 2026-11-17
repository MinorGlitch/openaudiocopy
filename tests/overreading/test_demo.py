"""Authored drive shifts use unchanged offline reference responses and normal jobs."""

import wave
from pathlib import Path

import pytest

from openaudiocopy.application.extraction import extract
from openaudiocopy.application.gaps import analyze_drive_gaps
from openaudiocopy.application.layout import discover_drive_layout
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.audio import MissingSamples
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.recovery import ReadMode, SecureSettings
from openaudiocopy.core.models.units import (
    SampleFrameCount,
    SampleFrameOffset,
    SampleFramePosition,
    SampleRange,
)
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.demo.audio import AlbumPcm
from openaudiocopy.demo.catalog import ALBUMS, Scenario
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.playback.disc import DiscSource
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.reading_settings import reading_settings


@pytest.mark.parametrize(
    "scenario",
    [
        Scenario.LEAD_IN,
        Scenario.LEAD_OUT,
        Scenario.LEAD_IN_UNREADABLE,
        Scenario.LEAD_OUT_UNREADABLE,
    ],
)
def test_demo_edge_scenarios_use_real_pipeline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scenario: Scenario
) -> None:
    monkeypatch.setenv("OPENAUDIOCOPY_VIRTUAL_FAST", "1")
    workspace = open_workspace(tmp_path / "workspace", ALBUMS[1], scenario)
    token = CancellationToken()
    discovery = discover_drive_layout(workspace.drive, token)
    drive = workspace.drive.with_layout(discovery.layout)
    preferences = Preferences()
    preferences.update({"drive/offset/overread": True})
    reading = reading_settings(preferences, drive, workspace.offsets)
    assert reading.overread and reading.correction == scenario.read_correction
    (tmp_path / "output").mkdir()
    plan = make_plan(
        drive.info,
        drive.layout,
        list(range(1, 7)),
        {},
        tmp_path / "output",
        ExtractionSettings(
            overread=reading.overread,
            read_offset_frames=reading.correction,
            use_accuraterip=True,
            use_ctdb=True,
            missing_samples=MissingSamples.PAD_SILENCE,
            read_mode=ReadMode.SECURE,
            secure=SecureSettings(align_reads=False, use_c2=True),
        ),
        output_mode=OutputMode.IMAGE,
        create_cue=True,
    )
    result = extract(
        plan,
        drive,
        token,
        lambda _: None,
        AccurateRipProvider(workspace.resources),
        FetchMode.OFFLINE,
        ctdb_provider=CTDBProvider(workspace.resources),
    )
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.outputs and len(result.outputs) == 1
    with wave.open(str(result.outputs[0].path), "rb") as stream:
        audio = stream.readframes(stream.getnframes())
    expected = AlbumPcm(ALBUMS[1].layout).read(
        SampleFramePosition(0), SampleFrameCount(len(audio) // 4)
    )
    unavailable = scenario in (
        Scenario.LEAD_IN_UNREADABLE,
        Scenario.LEAD_OUT_UNREADABLE,
    )
    assert any(t.missing_ranges for t in result.tracks) == unavailable
    if scenario == Scenario.LEAD_OUT_UNREADABLE:
        expected = expected[: -47 * 4] + bytes(47 * 4)
    assert audio == expected
    if not unavailable:
        assert all(
            t.accuraterip.status == VerificationStatus.VERIFIED for t in result.tracks
        )
        assert result.ctdb[0].status == VerificationStatus.VERIFIED


def test_gap_measurement_and_audition_use_the_same_edge_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAUDIOCOPY_VIRTUAL_FAST", "1")
    workspace = open_workspace(tmp_path, ALBUMS[1], Scenario.LEAD_IN)
    token = CancellationToken()
    drive = workspace.drive.with_layout(
        discover_drive_layout(workspace.drive, token).layout
    )
    settings = dict(correction=SampleFrameOffset(-47))
    without = analyze_drive_gaps(drive, token, **settings)
    with_edges = analyze_drive_gaps(drive, token, overread=True, **settings)
    assert without.gaps[0].measurement is not None
    assert with_edges.gaps[0].measurement is not None
    assert not without.gaps[0].measurement.complete
    assert with_edges.gaps[0].measurement.complete
    chunks = []
    DiscSource(drive, correction=SampleFrameOffset(-47), overread=True).stream(
        (SampleRange(SampleFramePosition(0), SampleFramePosition(100)),),
        token,
        chunks.append,
    )
    assert b"".join(chunks) == bytes(400)
