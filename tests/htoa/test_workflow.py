"""Use real discovery, analysis, extraction and playback with the closed demo."""

from pathlib import Path

import pytest
from support.audio import read_wave
from support.extraction_jobs import run_extraction, saved_manifest

from openaudiocopy.application.hidden_audio import analyze_hidden_audio
from openaudiocopy.application.layout import discover_drive_layout
from openaudiocopy.core.analysis.gaps import GapStatus
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.audio import GapPolicy
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.demo.backend import DemoConnection
from openaudiocopy.demo.catalog import Scenario, album_by_key
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.outputs.cue import render_cue


def test_unknown_first_pregap_can_fall_back_to_position_queries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = open_workspace(tmp_path, album_by_key("quick"), Scenario.GAP_AUDIO)

    def unavailable(*_args: object, **_kwargs: object) -> None:
        raise DeviceError(DeviceErrorCode.UNSUPPORTED, "Raw Q unavailable")

    monkeypatch.setattr(DemoConnection, "read_subchannel", unavailable)
    result = analyze_hidden_audio(workspace.drive, CancellationToken())
    assert result.drive.layout.tracks[0].pregap_start == 0
    assert result.drive.layout.tracks[0].pregap_known
    assert result.analysis.gaps[0].status == GapStatus.SOUND
    assert not result.discovery.reached_limit
    assert result.discovery.reason


def test_hidden_audio_reuses_the_measured_subchannel_address_correction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = open_workspace(tmp_path, album_by_key("quick"), Scenario.HTOA_NEGATIVE)
    read = DemoConnection.read_subchannel

    def shifted(
        self: DemoConnection,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
    ) -> bytes:
        return read(self, SectorAddress(start - 3), count, cancel)

    monkeypatch.setattr(DemoConnection, "read_subchannel", shifted)
    token = CancellationToken()
    layout = discover_drive_layout(workspace.drive, token).layout
    assert layout.tracks[0].pregap_known
    result = analyze_hidden_audio(workspace.drive.with_layout(layout), token)
    assert result.discovery.reached_limit
    assert result.analysis.gaps[0].status == GapStatus.SOUND
    assert result.drive.layout.tracks[0].pregap_start == -150


@pytest.mark.parametrize(
    ("scenario", "start", "status"),
    [
        # Like most drives, the default virtual drive reads the first pregap
        # back to sector -150. Some reach only part of it, or none.
        (Scenario.GAP_AUDIO, -150, GapStatus.SOUND),
        (Scenario.CLEAN, -150, GapStatus.SILENT),
        (Scenario.PARTIAL_PREGAP, -100, GapStatus.SILENT),
        (Scenario.TRACKS_ONLY, 0, GapStatus.SILENT),
        (Scenario.HTOA_NEGATIVE, -150, GapStatus.SOUND),
        (Scenario.HTOA_PARTIAL, -75, GapStatus.SOUND),
        (Scenario.HTOA_UNREADABLE, -150, GapStatus.INCONCLUSIVE),
    ],
)
def test_first_gap_analysis_and_separate_extraction(
    tmp_path: Path,
    scenario: Scenario,
    start: int,
    status: GapStatus,
) -> None:
    workspace = open_workspace(tmp_path / "workspace", album_by_key("quick"), scenario)
    token = CancellationToken()
    layout = discover_drive_layout(workspace.drive, token).layout
    drive = workspace.drive.with_layout(layout)
    result = analyze_hidden_audio(drive, token, secure=drive.secure_settings)
    assert result.drive.layout.toc_hash == layout.toc_hash
    assert len(result.analysis.gaps) == 1
    gap = result.analysis.gaps[0]
    assert gap.extent is not None and gap.extent.start == start * 588
    assert gap.status == status
    if status == GapStatus.INCONCLUSIVE:
        # Every frame is delivered; the unreadable beginning is only suspicious.
        assert gap.measurement is not None and gap.measurement.complete
        assert gap.reason == "The drive did not return this audio consistently"
        return

    output = tmp_path / "output"
    output.mkdir()
    plan = make_plan(
        result.drive.info,
        result.drive.layout,
        [],
        {},
        output,
        ExtractionSettings(),
        output_mode=OutputMode.RANGE,
        selection=gap.extent,
    )
    job = run_extraction(
        plan,
        result.drive,
        token,
        lambda _: None,
        provider=AccurateRipProvider(workspace.resources),
        mode=FetchMode.OFFLINE,
    )
    assert job.phase == JobPhase.COMPLETED, job.failure
    assert len(job.outputs) == 1
    pcm = read_wave(job.outputs[0].path)
    assert len(pcm) == (300 - start) * 2352
    assert pcm == workspace.backend.source.read(gap.extent.start, gap.extent.frames)
    assert plan.tracks[0].audio.verification.start == 300 * 588


@pytest.mark.parametrize(
    "mode", [OutputMode.TRACKS, OutputMode.IMAGE, OutputMode.INDICES]
)
def test_negative_hidden_audio_preserves_pcm_cue_and_frozen_verification(
    tmp_path: Path, mode: OutputMode
) -> None:
    workspace = open_workspace(
        tmp_path / "workspace", album_by_key("quick"), Scenario.HTOA_NEGATIVE
    )
    token = CancellationToken()
    layout = discover_drive_layout(workspace.drive, token).layout
    inspection = analyze_hidden_audio(workspace.drive.with_layout(layout), token)
    drive = inspection.drive
    destination = tmp_path / "output"
    destination.mkdir()
    plan = make_plan(
        drive.info,
        drive.layout,
        [t.number for t in drive.layout.tracks],
        {},
        destination,
        ExtractionSettings(gap_policy=GapPolicy.NEXT, use_ctdb=True),
        output_mode=mode,
        create_cue=mode != OutputMode.INDICES,
    )
    assert plan.output.files[0].spans[0].source.start == -150 * 588
    job = run_extraction(
        plan,
        drive,
        token,
        lambda _: None,
        provider=AccurateRipProvider(workspace.resources),
        mode=FetchMode.OFFLINE,
        ctdb_provider=CTDBProvider(workspace.resources),
    )
    assert job.phase == JobPhase.COMPLETED, job.failure
    for output, file in zip(job.outputs, plan.output.files, strict=True):
        expected = b"".join(
            workspace.backend.source.read(s.source.start, s.source.frames)
            for s in file.spans
        )
        assert read_wave(output.path) == expected
    assert all(t.accuraterip.status == VerificationStatus.VERIFIED for t in job.tracks)
    assert all(p.status == VerificationStatus.VERIFIED for p in job.ctdb)
    if plan.output.cue_sheets:
        cue = render_cue(plan.output.cue_sheets[0])
        assert "INDEX 00 00:00:00" in cue
        assert "INDEX 01 00:06:00" in cue
    if mode == OutputMode.IMAGE:
        assert job.log_path is not None
        text = job.log_path.read_text(encoding="utf-16")
        # EAC names no sectors for an image; the manifest records where the
        # image begins, inside the hidden audio before track 01.
        assert "\nSelected range\n" in text
        assert "Copy OK" in text
        manifest = saved_manifest(job)
        spans = manifest["result"]["file_passes"][0]["file"]["spans"]
        assert spans[0]["source"]["start"] == -150 * 588
