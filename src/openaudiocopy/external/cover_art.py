"""Cover Art Archive listings and selected images; remote URLs never drive I/O."""

import re

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.library.model import Artwork
from openaudiocopy.metadata.artwork import MAX_ARTWORK_BYTES, inspect_artwork
from openaudiocopy.metadata.models import CoverChoice

from .http import Request
from .json_fields import document, items, mbid, object_value, text
from .resources import FetchMode, ResourceClient

REDIRECT_HOSTS = ("coverartarchive.org", "archive.org", ".archive.org")


def parse_choices(data: bytes, release_id: str) -> tuple[CoverChoice, ...]:
    result = []
    for item in items(document(data).get("images"), 100):
        row = object_value(item)
        identifier = (
            text(row.get("id"))
            if isinstance(row.get("id"), str)
            else str(row.get("id"))
        )
        if not re.fullmatch(r"[0-9]{1,24}", identifier):
            raise ValueError("Invalid cover artwork identifier")
        types = [text(t) for t in items(row.get("types", []), 30)]
        role = (
            "front"
            if row.get("front") is True
            else "back"
            if row.get("back") is True
            else "other"
        )
        label = ", ".join(types) or "Artwork"
        comment = text(row.get("comment"))
        result.append(
            CoverChoice(
                release_id,
                identifier,
                f"{label}: {comment}" if comment else label,
                role,
                types=tuple(types),
            )
        )
    return tuple(result)


class CoverArtProvider:
    def __init__(self, client: ResourceClient) -> None:
        self.client = client

    def choices(
        self, release_id: str, cancel: CancellationToken, *, mode: FetchMode
    ) -> tuple[CoverChoice, ...]:
        release_id = mbid(release_id)
        resource = self.client.get(
            "cover-art-list-v1",
            Request(
                f"https://coverartarchive.org/release/{release_id}",
                1024 * 1024,
                redirect_hosts=REDIRECT_HOSTS,
            ),
            cancel,
            mode=mode,
            validate=lambda data: parse_choices(data, release_id),
        )
        return (
            ()
            if resource.response.status == 404
            else parse_choices(resource.response.body, release_id)
        )

    def fetch(
        self, choice: CoverChoice, cancel: CancellationToken, *, mode: FetchMode
    ) -> Artwork:
        release_id = mbid(choice.release_id)
        if not re.fullmatch(r"[0-9]{1,24}", choice.identifier):
            raise ValueError("Invalid cover artwork identifier")
        resource = self.client.get(
            "cover-art-image-v1",
            Request(
                f"https://coverartarchive.org/release/{release_id}/{choice.identifier}-1200",
                MAX_ARTWORK_BYTES,
                timeout=30,
                redirect_hosts=REDIRECT_HOSTS,
            ),
            cancel,
            mode=mode,
            validate=lambda data: inspect_artwork(data, role=choice.role),
            ttl=30 * 86400,
        )
        if resource.response.status == 404:
            raise ValueError("This cover image is unavailable")
        return inspect_artwork(resource.response.body, role=choice.role)
