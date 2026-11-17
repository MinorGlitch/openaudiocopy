"""Synthetic provider responses and real small PNGs; no personal metadata."""

import io
import json
from pathlib import Path

from PIL import Image

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.external.cache import ResponseCache
from openaudiocopy.external.http import Request, Response
from openaudiocopy.external.musicbrainz.disc import disc_id
from openaudiocopy.external.resources import ResourceClient

RELEASE = "11111111-1111-4111-8111-111111111111"
RECORDING = "22222222-2222-4222-8222-222222222222"


def png(color: str = "red") -> bytes:
    stream = io.BytesIO()
    Image.new("RGB", (16, 16), color).save(stream, format="PNG")
    return stream.getvalue()


def response(layout: DiscLayout) -> bytes:
    tracks = [
        {
            "position": i,
            "title": f"Lookup title {i}",
            "artist-credit": [
                {"name": "Track artist", "artist": {"name": "Track artist"}}
            ],
            "recording": {"id": RECORDING},
        }
        for i in range(1, len(layout.tracks) + 1)
    ]
    return json.dumps(
        {
            "id": disc_id(layout),
            "releases": [
                {
                    "id": RELEASE,
                    "title": "Lookup album",
                    "date": "2021-05-06",
                    "artist-credit": [
                        {"name": "Album artist", "joinphrase": " & "},
                        {"name": "Guest"},
                    ],
                    "genres": [{"name": "Jazz"}, {"name": "Fusion"}],
                    "media": [
                        {
                            "position": 1,
                            "discs": [{"id": disc_id(layout)}],
                            "tracks": tracks,
                        }
                    ],
                }
            ],
        }
    ).encode()


class FakeTransport:
    def __init__(self, layout: DiscLayout) -> None:
        self.body = response(layout)
        self.requests: list[Request] = []
        self.image = png()

    def send(self, request: Request, cancel: CancellationToken) -> Response:
        cancel.check()
        self.requests.append(request)
        if "/discid/" in request.url:
            return Response(200, self.body)
        if request.url.endswith("-1200"):
            return Response(200, self.image)
        return Response(
            200,
            json.dumps(
                {
                    "images": [
                        {
                            "id": "123",
                            "front": True,
                            "types": ["Front"],
                            "comment": "",
                            "image": "https://untrusted.invalid/image",
                        }
                    ]
                }
            ).encode(),
        )

    def client(self, tmp_path: Path) -> ResourceClient:
        return ResourceClient(self, ResponseCache(tmp_path / "responses.sqlite3"))
