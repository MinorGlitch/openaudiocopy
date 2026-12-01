"""A synthetic AccurateRip metadata service and its JSON document."""

import json

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.external.accuraterip.metadata import METADATA_URL
from openaudiocopy.external.http import Request, Response
from support.musicbrainz import png

ART_URL = "http://meta.accuraterip.com/albumart/0123456789ABCDEF0123"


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


class AccurateRipMetadataService:
    """Answer the AccurateRip metadata query and its album art."""

    def __init__(self, body: bytes | None = None, status: int = 200) -> None:
        self.body = json.dumps(payload()).encode() if body is None else body
        self.status = status
        self.image = png()

    def __call__(self, request: Request, cancel: CancellationToken) -> Response:
        if request.url == ART_URL:
            return Response(self.status, self.image)
        assert request.url == METADATA_URL
        return Response(self.status, self.body)
