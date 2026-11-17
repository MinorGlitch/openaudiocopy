"""GD3 uses the public SOAP contract without paid calls or personal credentials."""

import base64
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest
from outputs.helpers import image_drive

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.external.cache import ResponseCache
from openaudiocopy.external.gd3 import GD3Credentials, GD3Provider
from openaudiocopy.external.gd3.parser import disc_toc, parse_album, parse_matches
from openaudiocopy.external.gd3.soap import NAMESPACE, SOAP, prepare_response
from openaudiocopy.external.http import Request, Response, TransportError
from openaudiocopy.external.resources import FetchMode, ResourceClient
from openaudiocopy.metadata.errors import (
    MetadataConfigurationError,
    MetadataLookupError,
)

from .helpers import png

ACCOUNT = GD3Credentials("synthetic-user", "synthetic-secret")


def xml_field(parent: ET.Element, path: str) -> ET.Element:
    value = parent.find(path)
    assert value is not None
    return value


def envelope(operation: str, content: str, *, header: bool = False) -> bytes:
    auth = ""
    if header:
        auth = (
            f'<soap:Header><AuthHeader xmlns="{NAMESPACE}">'
            "<Username>synthetic-user</Username><Password>synthetic-secret</Password>"
            "<RequestID>42</RequestID></AuthHeader></soap:Header>"
        )
    return (
        f'<soap:Envelope xmlns:soap="{SOAP}">{auth}<soap:Body>'
        f'<{operation}Response xmlns="{NAMESPACE}"><{operation}Result>'
        f"{content}</{operation}Result></{operation}Response>"
        "</soap:Body></soap:Envelope>"
    ).encode()


def matches() -> bytes:
    return envelope(
        "MatchCDID",
        "".join(
            "<AlbumCode><MatchType>1</MatchType>"
            f"<AlbumCode>{identifier}</AlbumCode><Album>Edition {identifier}</Album>"
            "<Artist>Album artist</Artist><RequestID>42</RequestID></AlbumCode>"
            for identifier in (123, 456)
        ),
        header=True,
    )


def album(identifier: int = 456) -> bytes:
    picture = base64.b64encode(png()).decode()
    return envelope(
        "RetrieveAlbum",
        f"<AlbumCode>{identifier}</AlbumCode><Album>Detailed album</Album>"
        "<Artist>Album artist</Artist><Genre>Jazz</Genre><AlbumYear>2020</AlbumYear>"
        "<Compilation>true</Compilation><Publisher>Label</Publisher>"
        "<CatalogNumber>CAT-1</CatalogNumber><Country>GB</Country>"
        "<SubGenre1>Orchestral</SubGenre1><SubGenre3>Fusion</SubGenre3>"
        f"<AlbumImage>{picture}</AlbumImage><trackMeta>"
        + "".join(
            f"<TrackMeta><TrackNumber>{number}</TrackNumber>"
            f"<TrackName>Title {number}</TrackName>"
            f"<TrackArtist>Artist {number}</TrackArtist>"
            "<ComposerName>Composer</ComposerName><ConductorName>Conductor</ConductorName>"
            "<TrackLength>9999999</TrackLength>"
            "<SoloistsColl><Soloist><SoloistName>First</SoloistName></Soloist>"
            "<Soloist><SoloistName>Second</SoloistName></Soloist></SoloistsColl>"
            "</TrackMeta>"
            for number in (1, 2)
        )
        + "</trackMeta>",
    )


class Transport:
    def __init__(self) -> None:
        self.requests: list[Request] = []
        self.match_response = Response(200, matches())
        self.album_response = Response(200, album())

    def send(self, request: Request, cancel: CancellationToken) -> Response:
        cancel.check()
        self.requests.append(request)
        if b"MatchCDID" in request.body:
            return self.match_response
        return self.album_response


def client(transport: Transport, path: Path) -> ResourceClient:
    return ResourceClient(transport, ResponseCache(path / "gd3.sqlite3"))


def test_selected_album_is_retrieved_once_and_cached_without_credentials(
    tmp_path: Path,
) -> None:
    layout = image_drive().layout
    transport = Transport()
    resources = client(transport, tmp_path)
    provider = GD3Provider(resources, ACCOUNT)
    result = provider.lookup(layout, CancellationToken(), mode=FetchMode.ONLINE)
    assert len(result.candidates) == 2
    assert all(candidate.requires_details for candidate in result.candidates)
    assert len(transport.requests) == 1
    assert disc_toc(layout) == "153 165 178"
    first = transport.requests[0]
    request_xml = ET.fromstring(first.body)
    assert first.method == "POST" and first.url.endswith("/GD3.asmx")
    assert xml_field(request_xml, f".//{{{NAMESPACE}}}CDID").text == "153 165 178"
    assert request_xml.find(f".//{{{NAMESPACE}}}ProductCode") is None
    assert "synthetic-secret" not in repr(first)
    assert "synthetic-secret" not in repr(ACCOUNT)

    selected = provider.details(
        result.candidates[1], CancellationToken(), mode=FetchMode.ONLINE
    )
    assert not selected.requires_details
    assert selected.record.metadata.title == "Detailed album"
    assert selected.record.metadata.various_artists is True
    assert selected.record.metadata.disc_number is None
    assert selected.record.artwork[0].data == png()
    assert selected.record.artwork[0].media_type == "image/png"
    assert selected.details.labels[0].catalogue_number == "CAT-1"
    assert ("GENRE", "Jazz") in selected.record.tags
    assert ("GENRE", "Fusion") in selected.record.tags
    assert selected.record.tracks[0].tags[-2:] == (
        ("SOLOIST", "First"),
        ("SOLOIST", "Second"),
    )
    assert [(track.start, track.duration) for track in selected.record.tracks] == [
        (track.start, track.sectors) for track in layout.tracks
    ]
    assert len(transport.requests) == 2
    details_xml = ET.fromstring(transport.requests[1].body)
    assert xml_field(details_xml, f".//{{{NAMESPACE}}}AlbumID").text == "456"
    assert xml_field(details_xml, f".//{{{NAMESPACE}}}RequestID").text == "42"

    cached = resources.cache.load("gd3-metadata", first.storage_key, first.max_bytes)
    assert cached is not None
    assert b"synthetic-secret" not in cached.response.body
    assert b"synthetic-user" not in cached.response.body
    offline = GD3Provider(resources, ACCOUNT)
    saved = offline.lookup(layout, CancellationToken(), mode=FetchMode.OFFLINE)
    restored = offline.details(
        saved.candidates[1], CancellationToken(), mode=FetchMode.OFFLINE
    )
    assert restored.record.content_hash == selected.record.content_hash
    assert len(transport.requests) == 2


def test_account_cache_does_not_cross_accounts(tmp_path: Path) -> None:
    transport = Transport()
    resources = client(transport, tmp_path)
    GD3Provider(resources, ACCOUNT).lookup(
        image_drive().layout, CancellationToken(), mode=FetchMode.ONLINE
    )
    with pytest.raises(TransportError, match="cached"):
        GD3Provider(resources, GD3Credentials("another-user", "password")).lookup(
            image_drive().layout, CancellationToken(), mode=FetchMode.OFFLINE
        )
    assert len(transport.requests) == 1


@pytest.mark.parametrize(
    ("message", "error_type", "expected"),
    [
        ("Incorrect password synthetic-secret", MetadataConfigurationError, "account"),
        ("Exceeded lookups for synthetic-user", MetadataLookupError, "lookups remain"),
        ("Internal problem synthetic-secret", MetadataLookupError, "complete"),
    ],
)
def test_soap_faults_are_safe_and_not_cached(
    tmp_path: Path,
    message: str,
    error_type: type[ValueError],
    expected: str,
) -> None:
    transport = Transport()
    transport.match_response = Response(
        500,
        (
            f'<soap:Envelope xmlns:soap="{SOAP}"><soap:Body><soap:Fault>'
            f"<faultcode>soap:Server</faultcode><faultstring>{message}</faultstring>"
            "</soap:Fault></soap:Body></soap:Envelope>"
        ).encode(),
    )
    resources = client(transport, tmp_path)
    provider = GD3Provider(resources, ACCOUNT)
    with pytest.raises(error_type, match=expected) as caught:
        provider.lookup(
            image_drive().layout, CancellationToken(), mode=FetchMode.ONLINE
        )
    assert "synthetic-secret" not in str(caught.value)
    assert "synthetic-user" not in str(caught.value)
    request = transport.requests[0]
    assert (
        resources.cache.load("gd3-metadata", request.storage_key, request.max_bytes)
        is None
    )


@pytest.mark.parametrize(
    "change", ["missing", "duplicate", "foreign", "wrong_album", "image"]
)
def test_album_validation_rejects_bad_mapping_and_cover(change: str) -> None:
    layout = image_drive().layout
    match = parse_matches(matches(), layout)[1]
    root = ET.fromstring(album())
    listing = root.find(f".//{{{NAMESPACE}}}trackMeta")
    assert listing is not None
    if change == "missing":
        listing.remove(listing[-1])
    elif change == "duplicate":
        xml_field(listing[-1], f"{{{NAMESPACE}}}TrackNumber").text = "1"
    elif change == "foreign":
        xml_field(listing[-1], f"{{{NAMESPACE}}}TrackNumber").text = "3"
    elif change == "wrong_album":
        xml_field(root, f".//{{{NAMESPACE}}}AlbumCode").text = "999"
    else:
        xml_field(root, f".//{{{NAMESPACE}}}AlbumImage").text = "not base64!"
    with pytest.raises(ValueError):
        parse_album(ET.tostring(root), match, layout)


def test_bounded_xml_and_match_count() -> None:
    layout = image_drive().layout
    with pytest.raises(ValueError, match="declarations"):
        parse_matches(b'<!DOCTYPE x [<!ENTITY x "test">]>' + matches(), layout)
    with pytest.raises(ValueError, match="UTF-8"):
        parse_matches(matches().decode().encode("utf-16"), layout)
    root = ET.fromstring(matches())
    container = root.find(f".//{{{NAMESPACE}}}MatchCDIDResult")
    assert container is not None
    row = ET.tostring(container[0])
    for _ in range(200):
        container.append(ET.fromstring(row))
    with pytest.raises(ValueError, match="too many"):
        parse_matches(ET.tostring(root), layout)


def test_cancellation_and_missing_credentials_do_not_send(tmp_path: Path) -> None:
    transport = Transport()
    resources = client(transport, tmp_path)
    with pytest.raises(MetadataConfigurationError):
        GD3Provider(resources).lookup(
            image_drive().layout, CancellationToken(), mode=FetchMode.ONLINE
        )
    cancel = CancellationToken()
    cancel.cancel()
    with pytest.raises(JobCancelled):
        GD3Provider(resources, ACCOUNT).lookup(
            image_drive().layout, cancel, mode=FetchMode.ONLINE
        )
    assert not transport.requests


def test_only_request_identifier_survives_response_preparation() -> None:
    safe = prepare_response(Response(200, matches()))
    assert b"Password" not in safe.body
    assert b"Username" not in safe.body
    assert b"42" in safe.body
    assert prepare_response(safe).body == safe.body


def test_mixed_disc_keeps_audio_only_and_uses_real_audio_session_boundaries() -> None:
    from openaudiocopy.core.models.disc import (
        DiscLayout,
        DiscSession,
        DiscTrack,
        TrackKind,
    )
    from openaudiocopy.core.models.units import SectorAddress
    from openaudiocopy.metadata.selection import changes, select_changes

    audio = image_drive().layout
    layout = DiscLayout(
        media_id="mixed-gd3",
        tracks=(
            *audio.tracks,
            DiscTrack(3, SectorAddress(11428), SectorAddress(11500), TrackKind.DATA),
        ),
        sessions=(
            DiscSession(1, 1, 2, audio.lead_out),
            DiscSession(2, 3, 3, SectorAddress(11500)),
        ),
        lead_out=SectorAddress(11500),
    )
    assert disc_toc(layout) == "153 165 11578 11650"
    match = parse_matches(matches(), layout)[1]
    candidate = parse_album(album(), match, layout)
    assert [track.number for track in candidate.record.tracks] == [1, 2]
    assert candidate.record.lead_out == audio.lead_out
    current = parse_matches(matches(), audio)[1].candidate.record
    accepted = select_changes(
        current, candidate.record, changes(current, candidate.record)
    )
    assert accepted.metadata.title == "Detailed album"
    assert tuple(pair for pair in accepted.tags if pair[0] == "GENRE") == (
        ("GENRE", "Jazz"),
        ("GENRE", "Fusion"),
    )


def test_invalid_album_is_not_cached_and_does_not_refetch_match(tmp_path: Path) -> None:
    transport = Transport()
    transport.album_response = Response(200, album(123))
    resources = client(transport, tmp_path)
    provider = GD3Provider(resources, ACCOUNT)
    result = provider.lookup(
        image_drive().layout, CancellationToken(), mode=FetchMode.ONLINE
    )
    with pytest.raises(ValueError, match="different album"):
        provider.details(
            result.candidates[1], CancellationToken(), mode=FetchMode.ONLINE
        )
    request = transport.requests[-1]
    assert (
        resources.cache.load("gd3-metadata", request.storage_key, request.max_bytes)
        is None
    )
    assert len(transport.requests) == 2


def test_empty_lookup_is_not_an_error(tmp_path: Path) -> None:
    transport = Transport()
    transport.match_response = Response(200, envelope("MatchCDID", ""))
    provider = GD3Provider(client(transport, tmp_path), ACCOUNT)
    result = provider.lookup(
        image_drive().layout, CancellationToken(), mode=FetchMode.ONLINE
    )
    assert not result.candidates
    assert len(transport.requests) == 1


def test_eac_subscription_is_explicit_and_has_separate_cache(tmp_path: Path) -> None:
    transport = Transport()
    resources = client(transport, tmp_path)
    layout = image_drive().layout
    general = GD3Provider(resources, ACCOUNT)
    general.lookup(layout, CancellationToken(), mode=FetchMode.ONLINE)
    general_request = transport.requests[0]
    assert (
        ET.fromstring(general_request.body).find(f".//{{{NAMESPACE}}}ProductCode")
        is None
    )

    compatible = GD3Provider(resources, ACCOUNT, eac_subscription=True)
    with pytest.raises(TransportError, match="cached"):
        compatible.lookup(layout, CancellationToken(), mode=FetchMode.OFFLINE)
    assert len(transport.requests) == 1
    result = compatible.lookup(layout, CancellationToken(), mode=FetchMode.ONLINE)
    selected = compatible.details(
        result.candidates[1], CancellationToken(), mode=FetchMode.ONLINE
    )
    assert selected.record.metadata.title == "Detailed album"
    assert len(transport.requests) == 3
    eac_request = transport.requests[1]
    assert general_request.user_agent == "OpenAudioCopy/0.1"
    assert general_request.storage_key.startswith("gd3:")
    assert eac_request.storage_key.startswith("gd3-eac:")
    assert general_request.storage_key != eac_request.storage_key
    for request in transport.requests[1:]:
        root = ET.fromstring(request.body)
        assert xml_field(root, f".//{{{NAMESPACE}}}ProductCode").text == "EACCDRipper"
        assert request.user_agent == (
            "Mozilla/4.0 (compatible; MSIE 6.0; "
            "MS Web Services Client Protocol 4.0.30319.42000)"
        )
        assert "synthetic-secret" not in repr(request)
        cached = resources.cache.load(
            "gd3-metadata", request.storage_key, request.max_bytes
        )
        assert cached is not None
        assert b"synthetic-secret" not in cached.response.body
        assert b"synthetic-user" not in cached.response.body

    offline = GD3Provider(resources, ACCOUNT, eac_subscription=True)
    saved = offline.lookup(layout, CancellationToken(), mode=FetchMode.OFFLINE)
    restored = offline.details(
        saved.candidates[1], CancellationToken(), mode=FetchMode.OFFLINE
    )
    assert restored.record.content_hash == selected.record.content_hash
    assert len(transport.requests) == 3


def test_nullable_soap_array_rows_do_not_hide_real_album_or_tracks() -> None:
    nil = "{http://www.w3.org/2001/XMLSchema-instance}nil"
    layout = image_drive().layout
    lookup = ET.fromstring(matches())
    ET.SubElement(
        xml_field(lookup, f".//{{{NAMESPACE}}}MatchCDIDResult"),
        f"{{{NAMESPACE}}}AlbumCode",
        {nil: "true"},
    )
    found = parse_matches(ET.tostring(lookup), layout)
    assert [match.album_code for match in found] == [123, 456]

    details = ET.fromstring(album())
    tracks = xml_field(details, f".//{{{NAMESPACE}}}trackMeta")
    ET.SubElement(tracks, f"{{{NAMESPACE}}}TrackMeta", {nil: "true"})
    soloists = xml_field(tracks[0], f"{{{NAMESPACE}}}SoloistsColl")
    ET.SubElement(soloists, f"{{{NAMESPACE}}}Soloist", {nil: "1"})
    other = xml_field(tracks[1], f"{{{NAMESPACE}}}SoloistsColl")
    other.clear()
    ET.SubElement(other, f"{{{NAMESPACE}}}Soloist", {nil: "true"})
    legacy = ET.SubElement(tracks[1], f"{{{NAMESPACE}}}Soloists")
    ET.SubElement(legacy, f"{{{NAMESPACE}}}string", {nil: "true"})
    ET.SubElement(legacy, f"{{{NAMESPACE}}}string").text = "Legacy soloist"
    candidate = parse_album(ET.tostring(details), found[1], layout)
    assert len(candidate.record.tracks) == 2
    assert candidate.record.tracks[0].tags[-2:] == (
        ("SOLOIST", "First"),
        ("SOLOIST", "Second"),
    )
    assert candidate.record.tracks[1].tags[-1] == ("SOLOIST", "Legacy soloist")


@pytest.mark.parametrize("node", ["AlbumCode", "TrackMeta", "Soloist", "string"])
def test_nil_array_elements_with_content_are_rejected(node: str) -> None:
    nil = "{http://www.w3.org/2001/XMLSchema-instance}nil"
    layout = image_drive().layout
    if node == "AlbumCode":
        root = ET.fromstring(matches())
        container = xml_field(root, f".//{{{NAMESPACE}}}MatchCDIDResult")
    else:
        root = ET.fromstring(album())
        listing = xml_field(root, f".//{{{NAMESPACE}}}trackMeta")
        if node == "TrackMeta":
            container = listing
        elif node == "Soloist":
            container = xml_field(listing[0], f"{{{NAMESPACE}}}SoloistsColl")
        else:
            listing[0].remove(xml_field(listing[0], f"{{{NAMESPACE}}}SoloistsColl"))
            container = ET.SubElement(listing[0], f"{{{NAMESPACE}}}Soloists")
    ET.SubElement(
        container, f"{{{NAMESPACE}}}{node}", {nil: "true"}
    ).text = "unexpected"
    with pytest.raises(ValueError, match="content in a nil"):
        if node == "AlbumCode":
            parse_matches(ET.tostring(root), layout)
        else:
            parse_album(ET.tostring(root), parse_matches(matches(), layout)[1], layout)


def test_default_album_code_keeps_selected_request_identity() -> None:
    layout = image_drive().layout
    match = parse_matches(matches(), layout)[1]
    root = ET.fromstring(album())
    xml_field(root, f".//{{{NAMESPACE}}}AlbumCode").text = "0"
    details = xml_field(root, f".//{{{NAMESPACE}}}RetrieveAlbumResult")
    ET.SubElement(details, f"{{{NAMESPACE}}}AlbumID").text = "987654"
    for row in xml_field(details, f"{{{NAMESPACE}}}trackMeta"):
        ET.SubElement(row, f"{{{NAMESPACE}}}AlbumCode").text = "0"
    candidate = parse_album(ET.tostring(root), match, layout)
    assert candidate.release_id == "456"
    assert candidate.record.identifiers[0].scheme == "gd3-album"
    assert candidate.record.identifiers[0].value == "456"
    assert candidate.record.metadata.title == "Detailed album"
    assert [track.title for track in candidate.record.tracks] == ["Title 1", "Title 2"]
