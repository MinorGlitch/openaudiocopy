"""Synthetic GD3 SOAP responses and a service that answers with them."""

import base64
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.external.cache import ResponseCache
from openaudiocopy.external.gd3 import GD3Credentials
from openaudiocopy.external.gd3.soap import NAMESPACE, SOAP
from openaudiocopy.external.http import HttpTransport, Request, Response
from openaudiocopy.external.resources import ResourceClient
from support.musicbrainz import png

ACCOUNT = GD3Credentials("synthetic-user", "synthetic-secret")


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


class Gd3Service:
    """Answer GD3 album matches and album details from replaceable responses."""

    def __init__(self) -> None:
        self.match_response = Response(200, matches())
        self.album_response = Response(200, album())

    def __call__(self, request: Request, cancel: CancellationToken) -> Response:
        if b"MatchCDID" in request.body:
            return self.match_response
        return self.album_response


def client(transport: HttpTransport, path: Path) -> ResourceClient:
    return ResourceClient(transport, ResponseCache(path / "gd3.sqlite3"))
