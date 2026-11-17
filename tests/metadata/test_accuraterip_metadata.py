"""AccurateRip metadata protocol, native repeated values and bounded artwork."""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.models.disc import DiscLayout, DiscSession, DiscTrack, TrackKind
from openaudiocopy.core.models.units import SectorAddress
from openaudiocopy.external.accuraterip.metadata import (
    METADATA_URL,
    AccurateRipArtworkProvider,
    AccurateRipMetadataProvider,
)
from openaudiocopy.external.accuraterip.metadata_parser import (
    MAX_METADATA_BYTES,
    metadata_disc_id,
    parse_candidates,
)
from openaudiocopy.external.cache import ResponseCache
from openaudiocopy.external.http import Request, Response, TransportError
from openaudiocopy.external.musicbrainz.parser import parse_candidates as parse_mb
from openaudiocopy.external.resources import FetchMode, ResourceClient
from openaudiocopy.metadata.selection import changes, select_changes
from openaudiocopy.ui.metadata_records import record_from_disc
from openaudiocopy.ui.state import Disc, Track

from .helpers import png, response

ART_URL = "http://meta.accuraterip.com/albumart/0123456789ABCDEF0123"


def layout() -> DiscLayout:
    return DiscLayout(
        media_id="metadata",
        tracks=(
            DiscTrack(1, SectorAddress(0), SectorAddress(15000)),
            DiscTrack(2, SectorAddress(15000), SectorAddress(30000)),
        ),
        lead_out=SectorAddress(30000),
    )


def payload() -> dict:
    # The shape and CR separators follow the AccurateRip metadata service's
    # responses for a public disc. These values are entirely synthetic.
    return {
        "_tocid": "123",
        "Artist": "First Artist\rSecond Artist",
        "Album": "Example album",
        "Year": "2026",
        "Genre": "Rock\rPop",
        "Label": "Example Records",
        "Styles": "Alternative\rIndie",
        "CatalogNum": "EX-123",
        "UPC": "123456789012",
        "_albumid": "456",
        "_arturl": ART_URL,
        "tracks": [
            {
                "TrackNumber": str(number),
                "Title": f"Title {number}",
                "Artist": "Singer\rGuest",
                "Composers": "Writer One\r\nWriter Two",
                "Conductors": "Conductor One\rConductor Two",
                "ISRC": "USAAA2600001",
            }
            for number in (2, 1)
        ],
    }


class Transport:
    def __init__(self, body: bytes | None = None, status: int = 200) -> None:
        self.body = json.dumps(payload()).encode() if body is None else body
        self.status = status
        self.image = png()
        self.requests: list[Request] = []

    def send(self, request: Request, cancel: CancellationToken) -> Response:
        cancel.check()
        self.requests.append(request)
        if request.url == ART_URL:
            return Response(self.status, self.image)
        assert request.url == METADATA_URL
        return Response(self.status, self.body)

    def client(self, path: Path) -> ResourceClient:
        return ResourceClient(self, ResponseCache(path / "cache.sqlite3"))


def test_disc_id_has_native_request_format() -> None:
    assert metadata_disc_id(layout()) == "002-0000afc8-0001d4c1-06019002"


def test_parser_preserves_repeated_values_and_provider_track_numbers() -> None:
    candidate = parse_candidates(json.dumps(payload()).encode(), layout())[0]
    record = candidate.record
    assert record.metadata.artist == "First Artist; Second Artist"
    assert record.metadata.genre == "Rock; Pop"
    assert record.metadata.publisher == "Example Records"
    assert record.metadata.upc == "123456789012"
    assert record.metadata.disc_number is None
    assert record.metadata.various_artists is None
    assert ("ALBUMARTIST", "First Artist") in record.tags
    assert ("ALBUMARTIST", "Second Artist") in record.tags
    assert ("STYLE", "Indie") in record.tags
    assert ("CATALOGNUMBER", "EX-123") in record.tags
    assert [track.title for track in record.tracks] == ["Title 1", "Title 2"]
    assert record.tracks[0].tags == (
        ("ARTIST", "Singer"),
        ("ARTIST", "Guest"),
        ("COMPOSER", "Writer One"),
        ("COMPOSER", "Writer Two"),
        ("CONDUCTOR", "Conductor One"),
        ("CONDUCTOR", "Conductor Two"),
        ("ISRC", "USAAA2600001"),
    )
    assert record.toc_hash == layout().toc_hash
    assert candidate.details.labels[0].catalogue_number == "EX-123"
    assert candidate.covers[0].identifier == ART_URL
    assert candidate.covers[0].provider == "accuraterip"


def test_data_session_keeps_audio_extents_and_original_disc_identifier() -> None:
    original = layout()
    extra = DiscLayout(
        media_id="extra",
        tracks=(
            *original.tracks,
            DiscTrack(
                3, SectorAddress(41400), SectorAddress(42000), kind=TrackKind.DATA
            ),
        ),
        lead_out=SectorAddress(42000),
        sessions=(
            DiscSession(1, 1, 2, original.lead_out),
            DiscSession(2, 3, 3, SectorAddress(42000)),
        ),
    )
    candidate = parse_candidates(json.dumps(payload()).encode(), extra)[0]
    assert candidate.record.identifiers[0].value == metadata_disc_id(extra)
    assert candidate.record.identifiers[0].value != metadata_disc_id(original)
    assert candidate.record.tracks[-1].duration == 15000
    assert candidate.record.lead_out == original.lead_out
    current = record_from_disc(
        Disc(tracks=[Track(1, "Old track 1"), Track(2, "Old track 2")]), extra, b""
    )
    mb_record = parse_mb(response(original), original)[0].record
    assert candidate.record.toc_hash == current.toc_hash == mb_record.toc_hash
    accepted = select_changes(
        current, candidate.record, changes(current, candidate.record)
    )
    assert accepted.toc_hash == current.toc_hash
    assert accepted.tracks[-1].title == "Title 2"


def test_post_and_artwork_share_cache_without_personal_contact(tmp_path: Path) -> None:
    transport = Transport()
    client = transport.client(tmp_path)
    provider = AccurateRipMetadataProvider(client)
    result = provider.lookup(layout(), CancellationToken(), mode=FetchMode.ONLINE)
    request = transport.requests[0]
    assert request.method == "POST"
    assert request.headers == (("Content-Type", "application/json"),)
    assert json.loads(request.body) == {
        "accurateripdiscid": "002-0000afc8-0001d4c1-06019002"
    }
    assert request.user_agent.startswith("OpenAudioCopy/")

    offline = provider.lookup(layout(), CancellationToken(), mode=FetchMode.OFFLINE)
    assert (
        offline.candidates[0].record.content_hash
        == result.candidates[0].record.content_hash
    )
    assert len(transport.requests) == 1

    choice = result.candidates[0].covers[0]
    artwork = AccurateRipArtworkProvider(client)
    cover = artwork.fetch(choice, CancellationToken(), mode=FetchMode.ONLINE)
    assert cover.data == png()
    assert artwork.fetch(choice, CancellationToken(), mode=FetchMode.OFFLINE) == cover
    assert len(transport.requests) == 2


def test_different_disc_post_bodies_have_separate_cache_entries(tmp_path: Path) -> None:
    transport = Transport()
    client = transport.client(tmp_path)
    provider = AccurateRipMetadataProvider(client)
    first = layout()
    second = replace(
        first,
        tracks=(
            first.tracks[0],
            replace(first.tracks[1], end=SectorAddress(30001)),
        ),
        lead_out=SectorAddress(30001),
        sessions=(),
    )
    provider.lookup(first, CancellationToken(), mode=FetchMode.ONLINE)
    document = payload()
    document["Album"] = "Second album"
    transport.body = json.dumps(document).encode()
    provider.lookup(second, CancellationToken(), mode=FetchMode.ONLINE)
    assert len(transport.requests) == 2
    assert (
        provider.lookup(first, CancellationToken(), mode=FetchMode.OFFLINE)
        .candidates[0]
        .record.metadata.title
        == "Example album"
    )
    assert (
        provider.lookup(second, CancellationToken(), mode=FetchMode.OFFLINE)
        .candidates[0]
        .record.metadata.title
        == "Second album"
    )


@pytest.mark.parametrize(
    "failure", ["missing", "duplicate", "number", "type", "url", "invalid", "oversized"]
)
def test_invalid_responses_are_rejected_before_caching(
    tmp_path: Path, failure: str
) -> None:
    document = payload()
    if failure == "missing":
        document["tracks"].pop()
    elif failure == "duplicate":
        document["tracks"][0]["TrackNumber"] = "1"
    elif failure == "number":
        document["tracks"][0]["TrackNumber"] = "3"
    elif failure == "type":
        document["Artist"] = ["wrong type"]
    elif failure == "url":
        document["_arturl"] = "http://localhost/private"
    body = json.dumps(document).encode()
    if failure == "invalid":
        body = b"{}"
    elif failure == "oversized":
        body = b" " * (MAX_METADATA_BYTES + 1)
    transport = Transport(body)
    provider = AccurateRipMetadataProvider(transport.client(tmp_path))
    with pytest.raises(ValueError):
        provider.lookup(layout(), CancellationToken(), mode=FetchMode.ONLINE)
    with pytest.raises(TransportError):
        provider.lookup(layout(), CancellationToken(), mode=FetchMode.OFFLINE)


@pytest.mark.parametrize("status", [404, 503])
def test_not_found_and_service_failure_are_distinct(
    tmp_path: Path, status: int
) -> None:
    provider = AccurateRipMetadataProvider(Transport(status=status).client(tmp_path))
    if status == 404:
        assert not provider.lookup(
            layout(), CancellationToken(), mode=FetchMode.ONLINE
        ).candidates
    else:
        with pytest.raises(TransportError):
            provider.lookup(layout(), CancellationToken(), mode=FetchMode.ONLINE)


def test_cancelled_lookup_issues_no_request(tmp_path: Path) -> None:
    transport = Transport()
    provider = AccurateRipMetadataProvider(transport.client(tmp_path))
    token = CancellationToken()
    token.cancel()
    with pytest.raises(JobCancelled):
        provider.lookup(layout(), token, mode=FetchMode.ONLINE)
    assert not transport.requests


@pytest.mark.parametrize(
    "url",
    [
        "http://meta.accuraterip.com/albumart/123?file=secret",
        "http://meta.accuraterip.com:80/albumart/123",
        "http://meta.accuraterip.com/albumart/../123",
        "http://meta.accuraterip.com.evil.invalid/albumart/123",
        "file:///albumart/123",
    ],
)
def test_artwork_address_is_checked_again_at_fetch(tmp_path: Path, url: str) -> None:
    transport = Transport()
    choice = parse_candidates(json.dumps(payload()).encode(), layout())[0].covers[0]
    with pytest.raises(ValueError):
        AccurateRipArtworkProvider(transport.client(tmp_path)).fetch(
            replace(choice, identifier=url), CancellationToken(), mode=FetchMode.ONLINE
        )
    assert not transport.requests


def test_bad_artwork_is_not_cached(tmp_path: Path) -> None:
    transport = Transport()
    transport.image = png()[:40]
    provider = AccurateRipArtworkProvider(transport.client(tmp_path))
    choice = parse_candidates(json.dumps(payload()).encode(), layout())[0].covers[0]
    with pytest.raises(ValueError):
        provider.fetch(choice, CancellationToken(), mode=FetchMode.ONLINE)
    with pytest.raises(TransportError):
        provider.fetch(choice, CancellationToken(), mode=FetchMode.OFFLINE)


def test_cancellation_after_transport_does_not_cache_partial_job(
    tmp_path: Path,
) -> None:
    class CancellingTransport(Transport):
        def send(self, request: Request, cancel: CancellationToken) -> Response:
            result = super().send(request, cancel)
            cancel.cancel()
            return result

    provider = AccurateRipMetadataProvider(CancellingTransport().client(tmp_path))
    with pytest.raises(JobCancelled):
        provider.lookup(layout(), CancellationToken(), mode=FetchMode.ONLINE)
    with pytest.raises(TransportError):
        provider.lookup(layout(), CancellationToken(), mode=FetchMode.OFFLINE)
