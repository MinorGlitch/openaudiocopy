"""The ordinary hardware/session path handles damaged and stale virtual Q."""

from pathlib import Path

import pytest

from openaudiocopy.application.layout import discover_drive_layout
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.layout.settings import GapAccuracy, GapMethod, GapSettings
from openaudiocopy.demo.catalog import ALBUMS, Album, Scenario
from openaudiocopy.demo.workspace import open_workspace


@pytest.mark.parametrize("album", (ALBUMS[0], ALBUMS[1]))
@pytest.mark.parametrize("accuracy", (GapAccuracy.ACCURATE, GapAccuracy.SECURE))
def test_bad_addresses_recover_exact_virtual_boundaries(
    tmp_path: Path, album: Album, accuracy: GapAccuracy
) -> None:
    workspace = open_workspace(tmp_path, album, Scenario.GAP_Q_ERRORS)
    result = discover_drive_layout(
        workspace.drive,
        CancellationToken(),
        settings=GapSettings(GapMethod.A, accuracy),
    )
    assert result.complete, result.issues
    assert result.layout.tracks == album.layout.tracks
    reads = workspace.backend.subchannel_reads
    assert reads[album.layout.tracks[1].pregap_start - 1] >= 2
    assert reads[album.layout.tracks[-1].pregap_start - 2] >= 2
