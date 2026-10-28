"""Disc metadata enters the normal review, replacement-save and output flows."""

from dataclasses import replace
from pathlib import Path

from openaudiocopy.application.disc_metadata_provider import DiscMetadataProvider
from openaudiocopy.application.metadata import MetadataService
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.demo.catalog import ALBUMS, Scenario
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.library.model import AlbumMetadata
from openaudiocopy.library.repository import Library
from openaudiocopy.metadata.selection import changes, select_changes


def test_identifiers_require_review_and_preserve_unrelated_repeated_tags(
    tmp_path: Path,
) -> None:
    workspace = open_workspace(tmp_path, ALBUMS[1], Scenario.CLEAN)
    service = MetadataService(
        workspace.library_path, DiscMetadataProvider(workspace.drive)
    )
    candidate = (
        service.lookup(
            workspace.drive.layout,
            workspace.record,
            CancellationToken(),
            mode=FetchMode.OFFLINE,
        )
        .candidates[0]
        .record
    )
    existing = replace(
        candidate,
        metadata=AlbumMetadata(title="My title", upc="1234567890123"),
        tags=(("COMMENT", "One"), ("COMMENT", "Two"), ("BARCODE", "1234567890123")),
        tracks=tuple(
            replace(t, tags=(("ISRC", "USABC2600001"),)) for t in candidate.tracks
        ),
    )
    proposed = changes(existing, candidate)
    title_only = select_changes(
        existing, candidate, tuple(c for c in proposed if c.field == "title")
    )
    assert title_only.metadata.upc == existing.metadata.upc
    assert all(t.tags == (("ISRC", "USABC2600001"),) for t in title_only.tracks)
    accepted = select_changes(existing, candidate, proposed)
    assert accepted.metadata.upc == "5901234123457"
    assert ("ISRC", "GBABC2600001") in accepted.tracks[0].tags
    assert [(k, v) for k, v in accepted.tags if k == "COMMENT"] == [
        ("COMMENT", "One"),
        ("COMMENT", "Two"),
    ]
    saved = service.save(accepted, CancellationToken())
    assert (
        Library(workspace.library_path).get(saved.identifier).content_hash
        == accepted.content_hash
    )


def test_multiple_songwriters_remain_separate_after_review(tmp_path: Path) -> None:
    workspace = open_workspace(tmp_path, ALBUMS[1], Scenario.CLEAN)
    current = workspace.record
    candidate = replace(
        current,
        tracks=tuple(
            replace(t, tags=(("LYRICIST", "One"), ("LYRICIST", "Two")))
            for t in current.tracks
        ),
    )
    accepted = select_changes(current, candidate, changes(current, candidate))
    assert tuple(p for p in accepted.tracks[0].tags if p[0] == "LYRICIST") == (
        ("LYRICIST", "One"),
        ("LYRICIST", "Two"),
    )
