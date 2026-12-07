"""CD-Text Read capable drive: a drive marked unable is not asked for CD-Text."""

from pathlib import Path

from openaudiocopy.application.disc_metadata import MetadataStatus, read_disc_metadata
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.demo.catalog import ALBUMS, Scenario
from openaudiocopy.demo.workspace import open_workspace


def test_cd_text_is_read_from_a_capable_drive(tmp_path: Path) -> None:
    workspace = open_workspace(tmp_path, ALBUMS[1], Scenario.CLEAN)

    metadata = read_disc_metadata(workspace.drive, CancellationToken())

    assert metadata.text.status == MetadataStatus.READ


def test_a_drive_marked_unable_is_not_asked_and_its_codes_are_still_read(
    tmp_path: Path,
) -> None:
    workspace = open_workspace(tmp_path, ALBUMS[1], Scenario.CLEAN)
    drive = workspace.drive.with_cd_text(False)

    metadata = read_disc_metadata(drive, CancellationToken())

    assert metadata.text.status == MetadataStatus.OFF
    assert metadata.catalog.status == MetadataStatus.READ
    assert "CD-Text: Not read" in " ".join(metadata.notices)
