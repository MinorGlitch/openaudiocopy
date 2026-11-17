"""AccurateRip's separate metadata service, using the common HTTP/cache path."""

import json

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.library.model import Artwork
from openaudiocopy.metadata.artwork import MAX_ARTWORK_BYTES, inspect_artwork
from openaudiocopy.metadata.models import CoverChoice, LookupResult

from ..http import Request
from ..resources import FetchMode, ResourceClient
from .metadata_parser import (
    MAX_METADATA_BYTES,
    artwork_url,
    metadata_disc_id,
    parse_candidates,
)

# This service currently serves HTTP only; no credentials are sent. The official
# checksum database uses HTTPS independently of this metadata endpoint.
METADATA_URL = "http://meta.accuraterip.com/discmatch/"


class AccurateRipMetadataProvider:
    def __init__(self, client: ResourceClient) -> None:
        self.client = client

    def lookup(
        self, layout: DiscLayout, cancel: CancellationToken, *, mode: FetchMode
    ) -> LookupResult:
        body = json.dumps(
            {"accurateripdiscid": metadata_disc_id(layout)},
            separators=(",", ":"),
        ).encode("utf-8")
        request = Request(
            url=METADATA_URL,
            max_bytes=MAX_METADATA_BYTES,
            method="POST",
            body=body,
            headers=(("Content-Type", "application/json"),),
            minimum_interval=1.0,
        )
        resource = self.client.get(
            "accuraterip-metadata-v1",
            request,
            cancel,
            mode=mode,
            validate=lambda data: parse_candidates(data, layout),
            ttl=7 * 86400,
        )
        candidates = ()
        if resource.response.status != 404:
            candidates = parse_candidates(resource.response.body, layout)
        return LookupResult(candidates, resource.description)


class AccurateRipArtworkProvider:
    def __init__(self, client: ResourceClient) -> None:
        self.client = client

    def fetch(
        self, choice: CoverChoice, cancel: CancellationToken, *, mode: FetchMode
    ) -> Artwork:
        if choice.provider != "accuraterip" or choice.role != "front":
            raise ValueError("Invalid AccurateRip artwork choice")

        resource = self.client.get(
            "accuraterip-artwork-v1",
            Request(
                url=artwork_url(choice.identifier),
                max_bytes=MAX_ARTWORK_BYTES,
                timeout=30,
                minimum_interval=1.0,
            ),
            cancel,
            mode=mode,
            validate=inspect_artwork,
            ttl=30 * 86400,
        )
        if resource.response.status == 404:
            raise ValueError("This cover image is unavailable")
        return inspect_artwork(resource.response.body)
