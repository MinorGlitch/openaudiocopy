"""Every metadata provider uses ordinary adapters in the closed virtual workspace."""

from dataclasses import replace
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from openaudiocopy.application.metadata import ProviderSettings, metadata_services
from openaudiocopy.application.metadata_artwork import metadata_artwork
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.demo.catalog import ALBUMS, Album, Scenario, album_by_key
from openaudiocopy.demo.services import DemoTransport
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.external.gd3.soap import NAMESPACE, GD3Credentials
from openaudiocopy.external.http import (
    HttpxTransport,
    Request,
    Response,
    TransportError,
)
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.library.repository import Library
from openaudiocopy.metadata.selection import changes, select_changes


@pytest.mark.parametrize("album", ALBUMS, ids=lambda album: album.key)
def test_all_providers_review_save_and_fetch_covers_offline(
    tmp_path: Path, album: Album, monkeypatch: pytest.MonkeyPatch
) -> None:
    def public_request(
        self: HttpxTransport, request: Request, cancel: CancellationToken
    ) -> Response:
        raise AssertionError("Virtual metadata must not contact public services")

    monkeypatch.setattr(HttpxTransport, "send", public_request)
    workspace = open_workspace(tmp_path, album, Scenario.DAMAGED)
    services = metadata_services(
        workspace.library_path,
        workspace.resources,
        ProviderSettings(),
        gd3_credentials=GD3Credentials("virtual", "offline-demo-only"),
    )
    artwork = metadata_artwork(workspace.resources)
    cancel = CancellationToken()
    current = workspace.record
    toc_hash = current.toc_hash
    assert toc_hash is not None

    for identifier in ("accuraterip", "ctdb", "freedb", "gd3"):
        service = services[identifier]
        result = service.lookup(
            workspace.drive.layout, current, cancel, mode=FetchMode.OFFLINE
        )
        assert len(result.candidates) == (1 if identifier == "accuraterip" else 2)
        for candidate in result.candidates:
            candidate = service.details(candidate, cancel, mode=FetchMode.OFFLINE)
            assert not candidate.requires_details
            assert candidate.record.metadata.title == album.title
            assert [t.number for t in candidate.record.tracks] == [
                t.number for t in current.tracks
            ]
            assert candidate.record.lead_out == current.lead_out
            assert [(t.start, t.duration) for t in candidate.record.tracks] == [
                (t.start, t.duration) for t in current.tracks
            ]
            assert [t.title for t in candidate.record.tracks] == [
                t.title for t in current.tracks
            ]

            if candidate.record.artwork:
                cover = candidate.record.artwork[0]
            else:
                choices = artwork.choices(candidate, cancel, mode=FetchMode.OFFLINE)
                assert choices
                cover = artwork.fetch(choices[0], cancel, mode=FetchMode.OFFLINE)
            assert cover.media_type == "image/png"
            accepted = select_changes(
                current, candidate.record, changes(current, candidate.record)
            )
            accepted = service.save(replace(accepted, artwork=(cover,)), cancel)
            saved = Library(workspace.library_path).find_by_toc(toc_hash)
            assert any(record.content_hash == accepted.content_hash for record in saved)


def test_virtual_online_refresh_uses_the_same_closed_responses(tmp_path: Path) -> None:
    workspace = open_workspace(tmp_path, ALBUMS[1], Scenario.CLEAN)
    services = metadata_services(
        workspace.library_path,
        workspace.resources,
        ProviderSettings(gnudb_email="virtual@example.invalid"),
        gd3_credentials=GD3Credentials("virtual", "offline-demo-only"),
    )
    artwork = metadata_artwork(workspace.resources)
    cancel = CancellationToken()
    for identifier in ("accuraterip", "ctdb", "freedb", "gd3"):
        service = services[identifier]
        offline = service.lookup(
            workspace.drive.layout, workspace.record, cancel, mode=FetchMode.OFFLINE
        )
        refreshed = service.lookup(
            workspace.drive.layout, workspace.record, cancel, mode=FetchMode.REFRESH
        )
        assert [c.record.content_hash for c in refreshed.candidates] == [
            c.record.content_hash for c in offline.candidates
        ]
        candidate = service.details(
            refreshed.candidates[-1], cancel, mode=FetchMode.REFRESH
        )
        if candidate.record.artwork:
            assert candidate.record.artwork[0].data
        else:
            choices = artwork.choices(candidate, cancel, mode=FetchMode.REFRESH)
            assert artwork.fetch(choices[0], cancel, mode=FetchMode.REFRESH).data


@pytest.mark.parametrize("search", ["fast", "extensive"])
def test_ctdb_search_options_are_available_offline(tmp_path: Path, search: str) -> None:
    workspace = open_workspace(tmp_path, album_by_key("extra"), Scenario.CLEAN)
    service = metadata_services(
        workspace.library_path,
        workspace.resources,
        ProviderSettings(ctdb_search=search),
    )["ctdb"]
    result = service.lookup(
        workspace.drive.layout,
        workspace.record,
        CancellationToken(),
        mode=FetchMode.OFFLINE,
    )
    assert len(result.candidates) == 2


def test_post_requests_do_not_share_responses_by_endpoint() -> None:
    first = Request("https://example.invalid/query", 1024, method="POST", body=b"one")
    second = replace(first, body=b"two")
    transport = DemoTransport({first.storage_key: Response(200, b"first album")})
    assert transport.send(first, CancellationToken()).body == b"first album"
    with pytest.raises(TransportError, match="No bundled response"):
        transport.send(second, CancellationToken())
    with pytest.raises(TransportError, match="No bundled response"):
        transport.send(
            Request("https://example.invalid/other", 1024), CancellationToken()
        )


def test_cancelled_metadata_lookup_never_uses_cached_success(tmp_path: Path) -> None:
    workspace = open_workspace(tmp_path, ALBUMS[1], Scenario.CLEAN)
    services = metadata_services(
        workspace.library_path,
        workspace.resources,
        ProviderSettings(),
        gd3_credentials=GD3Credentials("virtual", "offline-demo-only"),
    )
    cancel = CancellationToken()
    cancel.cancel()
    for identifier in ("accuraterip", "ctdb", "freedb", "gd3"):
        with pytest.raises(JobCancelled):
            services[identifier].lookup(
                workspace.drive.layout,
                workspace.record,
                cancel,
                mode=FetchMode.OFFLINE,
            )


@pytest.mark.parametrize("album", ALBUMS, ids=lambda album: album.key)
def test_gd3_eac_subscription_works_in_closed_demo(
    tmp_path: Path, album: Album, monkeypatch: pytest.MonkeyPatch
) -> None:
    requests: list[Request] = []
    send = DemoTransport.send

    def record_request(
        self: DemoTransport, request: Request, cancel: CancellationToken
    ) -> Response:
        requests.append(request)
        return send(self, request, cancel)

    monkeypatch.setattr(DemoTransport, "send", record_request)
    workspace = open_workspace(tmp_path, album, Scenario.CLEAN)
    service = metadata_services(
        workspace.library_path,
        workspace.resources,
        ProviderSettings(gd3_eac_subscription=True),
        gd3_credentials=GD3Credentials("virtual", "offline-demo-only"),
    )["gd3"]
    cancel = CancellationToken()
    for mode in (FetchMode.OFFLINE, FetchMode.REFRESH):
        result = service.lookup(
            workspace.drive.layout, workspace.record, cancel, mode=mode
        )
        assert len(result.candidates) == 2
        details = service.details(result.candidates[-1], cancel, mode=mode)
        assert details.record.metadata.title == album.title
        assert details.record.artwork[0].media_type == "image/png"
        if mode == FetchMode.OFFLINE:
            assert not requests

    assert len(requests) == 2
    for request in requests:
        assert request.storage_key.startswith("gd3-eac:")
        assert request.user_agent == (
            "Mozilla/4.0 (compatible; MSIE 6.0; "
            "MS Web Services Client Protocol 4.0.30319.42000)"
        )
        root = ET.fromstring(request.body)
        product = root.find(f".//{{{NAMESPACE}}}ProductCode")
        assert product is not None and product.text == "EACCDRipper"
