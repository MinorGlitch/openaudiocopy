"""Catalog previews use ordinary virtual services without a physical disc or network."""

from pathlib import Path

import pytest
from core.test_catalog_extraction import reference_fade
from core.test_selected_extraction import read_wave

from openaudiocopy.application.extraction import extract
from openaudiocopy.application.layout import discover_drive_layout
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.catalog import CatalogSettings
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.demo.audio import AlbumPcm
from openaudiocopy.demo.catalog import Scenario, album_by_key
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.resources import FetchMode


@pytest.mark.parametrize("key", ["quick", "horizons", "night"])
def test_catalog_default_settings_in_virtual_albums(tmp_path: Path, key: str) -> None:
    album = album_by_key(key)
    workspace = open_workspace(tmp_path / "workspace", album, Scenario.CLEAN)
    token = CancellationToken()
    discovered = discover_drive_layout(workspace.drive, token)
    drive = workspace.drive.with_layout(discovered.layout)
    output = tmp_path / "output"
    output.mkdir()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {1: "First Light"},
        output,
        ExtractionSettings(use_accuraterip=True, use_ctdb=True),
        output_mode=OutputMode.CATALOG,
        catalog=CatalogSettings(),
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
    file = plan.output.files[0]
    source = AlbumPcm(album.layout)
    raw = b"".join(source.read(s.source.start, s.source.frames) for s in file.spans)
    assert read_wave(result.outputs[0].path) == reference_fade(raw, 88200, 88200)
    if key == "horizons":
        assert file.frames == 15 * 44100
        assert (
            file.spans[0].source.start == (drive.layout.tracks[0].start + 60 * 75) * 588
        )
        assert result.tracks[0].accuraterip.status == VerificationStatus.INCOMPLETE
    else:
        assert file.spans[0].source.start == drive.layout.tracks[0].start * 588
    assert result.ctdb[0].status == VerificationStatus.INCOMPLETE
    assert not result.repair_audio
