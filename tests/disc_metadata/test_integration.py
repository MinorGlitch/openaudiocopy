"""Disc identifiers reach published CUEs and codec tags through the shared job."""

from pathlib import Path

import pytest

from openaudiocopy.application.extraction import extract
from openaudiocopy.application.layout import discover_drive_layout
from openaudiocopy.audiofiles.metadata import read_file_metadata
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.cue.parser import parse_cue
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.encoding import FlacSettings, Mp3Settings, OutputPreset
from openaudiocopy.core.models.output import CueMetadataSettings
from openaudiocopy.core.planning.plan import (
    ExtractionPlan,
    ExtractionSettings,
    make_plan,
)
from openaudiocopy.demo.backend import DemoConnection
from openaudiocopy.demo.catalog import ALBUMS, Scenario
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.external.resources import FetchMode


@pytest.mark.parametrize("codec", ["wav", "flac", "mp3"])
def test_codes_are_prepared_before_output_and_encoding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, codec: str
) -> None:
    monkeypatch.setenv("OPENAUDIOCOPY_VIRTUAL_FAST", "1")
    workspace = open_workspace(tmp_path / "demo", ALBUMS[1], Scenario.CLEAN)
    token = CancellationToken()
    drive = workspace.drive.with_layout(
        discover_drive_layout(workspace.drive, token).layout
    )
    output = tmp_path / "output"
    output.mkdir()
    encodings = ()
    if codec != "wav":
        settings = FlacSettings() if codec == "flac" else Mp3Settings()
        encodings = (OutputPreset(identifier=codec, name=codec, settings=settings),)
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        output,
        ExtractionSettings(use_accuraterip=False, use_ctdb=False),
        create_cue=True,
        cue_metadata=CueMetadataSettings(read_codes=True),
        encodings=encodings,
        keep_wave=codec == "wav",
    )
    prepared: list[ExtractionPlan] = []
    result = extract(
        plan,
        drive,
        token,
        lambda _: None,
        None,
        FetchMode.OFFLINE,
        prepared=prepared.append,
    )
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert len(prepared) == 1 and prepared[0].job_id == plan.job_id
    assert prepared[0].tracks[0].tags == (("ISRC", "GBABC2600001"),)
    assert ("BARCODE", "5901234123457") in prepared[0].tags.values
    cues = list(output.rglob("*.cue"))
    assert len(cues) == 1
    cue = parse_cue(cues[0].read_bytes())
    assert ("BARCODE", "5901234123457") in cue.tags
    assert ("ISRC", "GBABC2600001") in cue.tracks[0].tags
    files = list(output.rglob(f"*.{codec}"))
    assert len(files) == 1
    if codec != "wav":
        metadata = read_file_metadata(files[0])
        assert ("ISRC", "GBABC2600001") in metadata.tags.values
        assert ("BARCODE", "5901234123457") in metadata.tags.values


def test_media_change_during_code_preparation_fails_before_audio(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = open_workspace(tmp_path / "demo", ALBUMS[1], Scenario.CLEAN)
    token = CancellationToken()
    drive = workspace.drive.with_layout(
        discover_drive_layout(workspace.drive, token).layout
    )
    output = tmp_path / "output"
    output.mkdir()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        output,
        create_cue=True,
        cue_metadata=CueMetadataSettings(read_codes=True),
    )

    def changed(self: DemoConnection, cancel: CancellationToken) -> str | None:
        raise DeviceError(DeviceErrorCode.MEDIA_CHANGED, "Disc changed")

    monkeypatch.setattr(DemoConnection, "read_catalog", changed)
    result = extract(plan, drive, token, lambda _: None, None, FetchMode.OFFLINE)
    assert result.phase == JobPhase.FAILED
    assert result.failure is not None and result.failure.code == "media_changed"
    assert not list(output.rglob("*.wav"))
    assert not list(output.rglob("*.cue"))
