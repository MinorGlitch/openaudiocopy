"""Saved collections use frozen provider responses without an inserted drive."""

from pathlib import Path

import pytest

from openaudiocopy.application.metadata import ProviderSettings, metadata_services
from openaudiocopy.application.metadata_batch import run_lookups
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.demo.catalog import ALBUMS, Album, Scenario, album_by_key
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.external.gd3.soap import GD3Credentials
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.library.lookups import LookupState, LookupStore
from openaudiocopy.library.query import LibraryQuery, search_library
from openaudiocopy.library.repository import Library


@pytest.mark.parametrize(
    "provider", ["musicbrainz", "accuraterip", "ctdb", "freedb", "gd3"]
)
def test_all_providers_lookup_saved_virtual_discs(
    tmp_path: Path, provider: str
) -> None:
    workspace = open_workspace(tmp_path, album_by_key("quick"), Scenario.LIBRARY)
    library = Library(workspace.library_path)
    rows = search_library(library, LibraryQuery(), CancellationToken()).rows
    complete = tuple(row for row in rows if row.toc_hash)
    store = LookupStore(library)
    store.enqueue(complete, provider, CancellationToken())
    services = metadata_services(
        library.path,
        workspace.resources,
        ProviderSettings(),
        gd3_credentials=GD3Credentials("virtual", "offline-demo-only"),
    )
    run_lookups(
        store, services, CancellationToken(), lambda _: None, mode=FetchMode.OFFLINE
    )
    jobs, _ = store.list()
    assert all(job.state == LookupState.READY for job in jobs), [
        (job.title, job.message) for job in jobs
    ]
    assert library.count() == len(rows)


@pytest.mark.parametrize("album", ALBUMS, ids=lambda album: album.key)
def test_collection_responses_preserve_current_album_lookup(
    tmp_path: Path, album: Album
) -> None:
    workspace = open_workspace(tmp_path, album, Scenario.CLEAN)
    service = metadata_services(
        workspace.library_path, workspace.resources, ProviderSettings()
    )["musicbrainz"]
    lookup = service.lookup(
        workspace.drive.layout,
        workspace.record,
        CancellationToken(),
        mode=FetchMode.OFFLINE,
    )
    assert lookup.candidates[0].record.metadata.title == album.title
