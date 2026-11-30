"""CTDB lookup contracts from its XML types, server source and public responses."""

from dataclasses import replace
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from outputs.helpers import image_drive

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.models.disc import DiscLayout, DiscSession, DiscTrack, TrackKind
from openaudiocopy.core.models.units import SectorAddress
from openaudiocopy.core.verification.ctdb.disc import lookup_toc
from openaudiocopy.external.cache import ResponseCache
from openaudiocopy.external.ctdb.metadata import CTDBMetadataProvider
from openaudiocopy.external.ctdb.metadata_artwork import CTDBArtworkProvider, cover_url
from openaudiocopy.external.ctdb.metadata_response import (
    MAX_METADATA_BYTES,
    parse_candidates,
)
from openaudiocopy.external.http import Request, Response, TransportError
from openaudiocopy.external.resources import FetchMode, ResourceClient
from openaudiocopy.metadata.models import CoverChoice

from .helpers import RELEASE, png

NAMESPACE = "http://db.cuetools.net/ns/mmd-1.0#"
COVER = f"http://coverartarchive.org/release/{RELEASE}/123.jpg"


def response(content: str = "") -> bytes:
    return f'<ctdb xmlns="{NAMESPACE}"><entry/>{content}</ctdb>'.encode()


def record(
    tracks: str = '<track name="One"/><track name="Two" artist="Guest"/>',
    extra: str = "",
) -> str:
    return f'''<metadata source="musicbrainz" id="{RELEASE}" album="Album"
      artist="Group" year="2022" genre="Jazz" barcode="1234567890123"
      discnumber="2" disccount="3" discname="Live">
      <extra>A comment</extra>
      <label name="Label One" catno="L-1"/>
      <label name="Label Two" catno="L-2"/>
      <release date="2022-06-07" country="GB"/>
      <release date="2023" country="US"/>
      {tracks}{extra}
    </metadata>'''


class Transport:
    def __init__(self, body: bytes, status: int = 200) -> None:
        self.body = body
        self.status = status
        self.requests: list[Request] = []

    def send(self, request: Request, cancel: CancellationToken) -> Response:
        cancel.check()
        self.requests.append(request)
        return Response(status=self.status, body=self.body)

    def resources(self, path: Path) -> ResourceClient:
        return ResourceClient(self, ResponseCache(path / "ctdb-cache.sqlite3"))


def test_metadata_lookup_keeps_absolute_toc_and_multiple_native_results(
    tmp_path: Path,
) -> None:
    layout = image_drive().layout
    payload = response(
        record()
        + '<metadata source="freedb" id="jazz/12345678" album="Another edition">'
        '<track name="First"/><track name="Second"/></metadata>'
    )
    transport = Transport(payload)
    provider = CTDBMetadataProvider(transport.resources(tmp_path))
    result = provider.lookup(layout, CancellationToken(), mode=FetchMode.ONLINE)
    assert len(result.candidates) == 2
    first, second = result.candidates
    assert first.record.metadata.title == "Album"
    assert first.record.metadata.disc_number == 2
    assert first.record.metadata.disc_count == 3
    assert first.record.metadata.various_artists is None
    assert first.record.metadata.extended == "A comment"
    assert [track.artist for track in first.record.tracks] == ["Group", "Guest"]
    assert [(track.start, track.duration) for track in first.record.tracks] == [
        (3, 12),
        (15, 13),
    ]
    assert first.record.lead_out == 28
    assert first.release_id == RELEASE
    assert ("MUSICBRAINZ_ALBUMID", RELEASE) in first.record.tags
    assert [(label.name, label.catalogue_number) for label in first.details.labels] == [
        ("Label One", "L-1"),
        ("Label Two", "L-2"),
    ]
    assert first.details.date == "2022-06-07; 2023"
    assert first.details.country == "GB; US"
    assert second.record.metadata.disc_number is None
    assert second.record.metadata.disc_count is None
    assert second.source == "CUETools DB · freedb"
    assert parse_qs(urlsplit(transport.requests[0].url).query) == {
        "version": ["3"],
        "ctdb": ["0"],
        "fuzzy": ["0"],
        "metadata": ["default"],
        "toc": ["3:15:28"],
    }
    assert transport.requests[0].minimum_interval >= 1
    offline = provider.lookup(layout, CancellationToken(), mode=FetchMode.OFFLINE)
    assert [item.record.content_hash for item in offline.candidates] == [
        item.record.content_hash for item in result.candidates
    ]
    assert len(transport.requests) == 1


def test_full_toc_keeps_data_markers_and_candidates_keep_audio_session_bounds() -> None:
    original = image_drive().layout
    layout = DiscLayout(
        media_id="extra",
        tracks=(
            *original.tracks,
            DiscTrack(
                3, SectorAddress(11428), SectorAddress(11500), kind=TrackKind.DATA
            ),
        ),
        lead_out=SectorAddress(11500),
        sessions=(
            DiscSession(1, 1, 2, original.lead_out),
            DiscSession(2, 3, 3, SectorAddress(11500)),
        ),
    )
    assert lookup_toc(layout) == "3:15:-11428:11500"
    for tracks in (
        '<track name="One"/><track name="Two"/>',
        '<track name="One"/><track name="Two"/><track name="Data"/>',
    ):
        candidate = parse_candidates(response(record(tracks)), layout)[0]
        assert [track.number for track in candidate.record.tracks] == [1, 2]
        assert candidate.record.tracks[-1].duration == 13
        assert candidate.record.lead_out == 28


def test_leading_data_track_is_not_used_as_audio_metadata() -> None:
    layout = DiscLayout(
        media_id="leading-data",
        tracks=(
            DiscTrack(1, SectorAddress(0), SectorAddress(30), kind=TrackKind.DATA),
            DiscTrack(2, SectorAddress(30), SectorAddress(60)),
            DiscTrack(3, SectorAddress(60), SectorAddress(100)),
        ),
        lead_out=SectorAddress(100),
    )
    assert lookup_toc(layout) == "-0:30:60:100"
    for tracks in (
        '<track name="One"/><track name="Two"/>',
        '<track name="Data"/><track name="One"/><track name="Two"/>',
    ):
        candidate = parse_candidates(response(record(tracks)), layout)[0]
        assert [(track.number, track.title) for track in candidate.record.tracks] == [
            (2, "One"),
            (3, "Two"),
        ]


@pytest.mark.parametrize("search", ["fast", "default", "extensive"])
def test_ctdb_search_modes_have_distinct_cached_queries(
    tmp_path: Path, search: str
) -> None:
    transport = Transport(response())
    provider = CTDBMetadataProvider(transport.resources(tmp_path), search=search)
    assert not provider.lookup(
        image_drive().layout, CancellationToken(), mode=FetchMode.ONLINE
    ).candidates
    assert parse_qs(urlsplit(transport.requests[0].url).query)["metadata"] == [search]


@pytest.mark.parametrize("body", [response(), response("<metadata/>")])
def test_live_empty_element_convention_is_absent_metadata(body: bytes) -> None:
    assert parse_candidates(body, image_drive().layout) == ()


@pytest.mark.parametrize(
    "body",
    [
        b"not XML",
        b'<ctdb xmlns="wrong"/>',
        f'<!DOCTYPE ctdb [<!ENTITY x "expanded">]><ctdb xmlns="{NAMESPACE}"/>'.encode(),
        response(record('<track name="Missing second track"/>')),
        response(record()).replace(b'discnumber="2"', b'discnumber="4"'),
        response(record()).replace(b'disccount="3"', b'disccount="many"'),
        response(record()).replace(b'source="musicbrainz"', b'source=""'),
        response('<metadata source="freedb"/>'),
        response("<metadata/>" * 201),
        response(
            "<metadata><extra>" + "x" * MAX_METADATA_BYTES + "</extra></metadata>"
        ),
        response("<unexpected/>"),
    ],
)
def test_invalid_payloads_are_never_cached(tmp_path: Path, body: bytes) -> None:
    transport = Transport(body)
    provider = CTDBMetadataProvider(transport.resources(tmp_path))
    with pytest.raises(ValueError):
        provider.lookup(
            image_drive().layout, CancellationToken(), mode=FetchMode.ONLINE
        )
    with pytest.raises(TransportError):
        provider.lookup(
            image_drive().layout, CancellationToken(), mode=FetchMode.OFFLINE
        )
    assert len(transport.requests) == 1


def test_cancelled_lookup_never_contacts_service(tmp_path: Path) -> None:
    transport = Transport(response(record()))
    provider = CTDBMetadataProvider(transport.resources(tmp_path))
    cancel = CancellationToken()
    cancel.cancel()
    with pytest.raises(JobCancelled):
        provider.lookup(image_drive().layout, cancel, mode=FetchMode.ONLINE)
    assert not transport.requests


@pytest.mark.parametrize("status", [404, 503])
def test_missing_results_are_distinct_from_service_failure(
    tmp_path: Path, status: int
) -> None:
    transport = Transport(b"", status)
    provider = CTDBMetadataProvider(transport.resources(tmp_path))
    if status == 404:
        assert not provider.lookup(
            image_drive().layout, CancellationToken(), mode=FetchMode.ONLINE
        ).candidates
    else:
        with pytest.raises(TransportError, match="503"):
            provider.lookup(
                image_drive().layout, CancellationToken(), mode=FetchMode.ONLINE
            )


def test_cover_choices_and_download_share_normal_cache_and_image_validation(
    tmp_path: Path,
) -> None:
    candidate = parse_candidates(
        response(record(extra=f'<coverart uri="{COVER}" primary="true"/>')),
        image_drive().layout,
    )[0]
    assert len(candidate.covers) == 1
    choice = candidate.covers[0]
    assert choice.identifier == COVER.replace("http:", "https:")
    assert choice.provider == "ctdb" and choice.role == "front"
    transport = Transport(png())
    provider = CTDBArtworkProvider(transport.resources(tmp_path))
    artwork = provider.fetch(choice, CancellationToken(), mode=FetchMode.ONLINE)
    assert artwork.data == png() and artwork.role == "front"
    assert (
        provider.fetch(choice, CancellationToken(), mode=FetchMode.OFFLINE) == artwork
    )
    assert len(transport.requests) == 1
    assert transport.requests[0].redirect_hosts == (
        "coverartarchive.org",
        "archive.org",
        ".archive.org",
    )
    with pytest.raises(ValueError):
        provider.fetch(
            replace(choice, provider="other"),
            CancellationToken(),
            mode=FetchMode.ONLINE,
        )
    assert len(transport.requests) == 1


@pytest.mark.parametrize(
    "url",
    [
        "https://127.0.0.1/private",
        "https://localhost/secret",
        "https://i.discogs.com.evil.invalid/pic.jpg",
        "https://i.discogs.com:8443/pic.jpg",
        "https://name:secret@i.discogs.com/pic.jpg",
        "https://api.discogs.com/users/example",
        "https://coverartarchive.org/anything.jpg",
        "file:///tmp/pic.jpg",
        "https://i.discogs.com/pic.jpg#fragment",
    ],
)
def test_unknown_artwork_locations_do_not_drive_io(tmp_path: Path, url: str) -> None:
    candidate = parse_candidates(
        response(record(extra=f'<coverart uri="{url}"/>')),
        image_drive().layout,
    )[0]
    assert not candidate.covers
    transport = Transport(png())
    provider = CTDBArtworkProvider(transport.resources(tmp_path))
    choice = CoverChoice("", url, "Cover", "front", provider="ctdb")
    with pytest.raises(ValueError):
        provider.fetch(choice, CancellationToken(), mode=FetchMode.ONLINE)
    assert not transport.requests


def test_supported_legacy_discogs_images_are_upgraded_to_https() -> None:
    assert cover_url("http://api.discogs.com/images/R-123.jpg") == (
        "https://api.discogs.com/images/R-123.jpg"
    )
