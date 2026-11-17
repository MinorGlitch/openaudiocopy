"""The realistic virtual workspace uses MP3 through the ordinary offline pipeline."""

from pathlib import Path

import pytest

from openaudiocopy.application.extraction import extract
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.codec import ValidationKind
from openaudiocopy.core.models.encoding import Mp3Settings, OutputPreset
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.demo.catalog import Scenario, album_by_key
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.outputs.report import result_text


def test_virtual_mp3_keeps_accuraterip_and_ctdb_source_checksums(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAUDIOCOPY_VIRTUAL_FAST", "1")
    workspace = open_workspace(
        tmp_path / "workspace", album_by_key("quick"), Scenario.CLEAN
    )
    drive = workspace.drive
    plan = make_plan(
        drive.info,
        drive.layout,
        [t.number for t in drive.layout.tracks],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=True, use_ctdb=True),
        encodings=(
            OutputPreset(),
            OutputPreset(identifier="mp3", settings=Mp3Settings()),
        ),
        encoding_workers=2,
    )
    result = extract(
        plan,
        drive,
        CancellationToken(),
        lambda _: None,
        AccurateRipProvider(workspace.resources),
        FetchMode.OFFLINE,
        ctdb_provider=CTDBProvider(workspace.resources),
    )
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert all(
        t.accuraterip.status == VerificationStatus.VERIFIED for t in result.tracks
    )
    assert result.ctdb[0].status == VerificationStatus.VERIFIED
    lossy = [output for output in result.outputs if output.path.suffix == ".mp3"]
    assert lossy and all(
        o.validation and o.validation.kind == ValidationKind.LOSSY_AUDIO for o in lossy
    )
    assert "source audio before encoding" in result_text(result)
    assert not result.retained_audio
