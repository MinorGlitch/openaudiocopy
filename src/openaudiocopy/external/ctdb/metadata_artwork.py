"""Fetch CTDB cover choices only from the image services used by its providers."""

import re
from urllib.parse import urlsplit, urlunsplit

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.library.model import Artwork
from openaudiocopy.metadata.artwork import MAX_ARTWORK_BYTES, inspect_artwork
from openaudiocopy.metadata.models import CoverChoice

from ..http import Request
from ..resources import FetchMode, ResourceClient

CAA_HOSTS = ("coverartarchive.org", "archive.org", ".archive.org")
DISCOGS_HOSTS = ("api.discogs.com", "i.discogs.com", "img.discogs.com")
CAA_PATH = re.compile(
    r"/release/[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}/"
    r"[0-9]{1,24}(?:-(?:250|500|1200))?\.(?:jpg|png)"
)


def cover_url(value: str) -> str:
    """Upgrade known public artwork hosts; reject arbitrary server-supplied URLs."""
    if len(value) > 4096 or any(ord(character) < 33 for character in value):
        raise ValueError("Invalid CTDB artwork address")
    parsed = urlsplit(value)
    if (
        parsed.scheme not in ("http", "https")
        or parsed.username is not None
        or parsed.password is not None
        or parsed.port not in (None, 80 if parsed.scheme == "http" else 443)
        or parsed.fragment
        or parsed.hostname not in ("coverartarchive.org", *DISCOGS_HOSTS)
    ):
        raise ValueError("Unsupported CTDB artwork address")
    if parsed.hostname == "coverartarchive.org" and (
        not CAA_PATH.fullmatch(parsed.path) or parsed.query
    ):
        raise ValueError("Invalid Cover Art Archive address")
    if parsed.hostname == "api.discogs.com" and not parsed.path.startswith("/images/"):
        raise ValueError("Invalid Discogs artwork address")
    return urlunsplit(parsed._replace(scheme="https", netloc=parsed.hostname or ""))


class CTDBArtworkProvider:
    def __init__(self, resources: ResourceClient) -> None:
        self.resources = resources

    def fetch(
        self, choice: CoverChoice, cancel: CancellationToken, *, mode: FetchMode
    ) -> Artwork:
        if choice.provider != "ctdb":
            raise ValueError("Artwork belongs to another provider")
        url = cover_url(choice.identifier)
        hosts = DISCOGS_HOSTS
        if urlsplit(url).hostname == "coverartarchive.org":
            hosts = CAA_HOSTS
        resource = self.resources.get(
            "ctdb-artwork-v1",
            Request(
                url=url,
                max_bytes=MAX_ARTWORK_BYTES,
                timeout=30,
                redirect_hosts=hosts,
                minimum_interval=1.0,
            ),
            cancel,
            mode=mode,
            validate=lambda data: inspect_artwork(data, role=choice.role),
            ttl=30 * 86400,
        )
        if resource.response.status == 404:
            raise ValueError("This cover image is unavailable")
        return inspect_artwork(resource.response.body, role=choice.role)
