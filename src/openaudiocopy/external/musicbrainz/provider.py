"""Read-only MusicBrainz lookups through the shared cache and HTTP policies."""

from urllib.parse import urlencode

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.metadata.errors import MetadataConfigurationError
from openaudiocopy.metadata.models import LookupResult

from ..http import Request
from ..resources import FetchMode, ResourceClient
from .disc import disc_id
from .parser import parse_candidates


class MusicBrainzProvider:
    def __init__(self, client: ResourceClient, contact: str = "") -> None:
        self.client, self.contact = client, contact.strip()

    def lookup(
        self, layout: DiscLayout, cancel: CancellationToken, *, mode: FetchMode
    ) -> LookupResult:
        if not self.contact and mode != FetchMode.OFFLINE:
            raise MetadataConfigurationError(
                "Add a contact email or website in the MusicBrainz options "
                "(Database Options) before searching MusicBrainz, "
                "or choose Work offline."
            )
        query = urlencode(
            {
                "fmt": "json",
                "cdstubs": "no",
                "inc": "recordings artist-credits genres release-groups labels",
            }
        )
        request = Request(
            url=f"https://musicbrainz.org/ws/2/discid/{disc_id(layout)}?{query}",
            max_bytes=8 * 1024 * 1024,
            user_agent=f"OpenAudioCopy/0.1 ({self.contact})"
            if self.contact
            else "OpenAudioCopy/0.1",
            minimum_interval=1.1,
        )
        resource = self.client.get(
            "musicbrainz-disc-v1",
            request,
            cancel,
            mode=mode,
            validate=lambda data: parse_candidates(data, layout),
            ttl=7 * 86400,
        )
        matches = (
            ()
            if resource.response.status == 404
            else parse_candidates(resource.response.body, layout)
        )
        return LookupResult(matches, resource.description)
