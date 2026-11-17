"""CUETools DB metadata lookup, separate from verification and repair records."""

from urllib.parse import urlencode

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.disc import DiscLayout, TrackKind
from openaudiocopy.metadata.models import LookupResult

from ..http import Request
from ..resources import FetchMode, ResourceClient
from .metadata_response import MAX_METADATA_BYTES, parse_candidates
from .provider import BASE_URL

SEARCH_MODES = ("default", "fast", "extensive")


def metadata_toc(layout: DiscLayout) -> str:
    """CUETools' full TOC convention uses absolute LBAs and marks data with '-'."""
    if not any(track.kind == TrackKind.AUDIO for track in layout.tracks):
        raise ValueError("Metadata lookup requires audio tracks")
    if any(track.start < 0 for track in layout.tracks):
        raise ValueError("CTDB metadata requires nonnegative track starts")
    positions = [
        ("-" if track.kind == TrackKind.DATA else "") + str(track.start)
        for track in layout.tracks
    ]
    return ":".join((*positions, str(layout.lead_out)))


class CTDBMetadataProvider:
    def __init__(
        self,
        resources: ResourceClient,
        search: str = "default",
        base_url: str = BASE_URL,
    ) -> None:
        if search not in SEARCH_MODES:
            raise ValueError("Unknown CUETools DB metadata search mode")
        self.resources = resources
        self.search = search
        self.base_url = base_url.rstrip("/")

    def lookup(
        self, layout: DiscLayout, cancel: CancellationToken, *, mode: FetchMode
    ) -> LookupResult:
        cancel.check()
        query = urlencode(
            {
                "version": 3,
                "ctdb": 0,
                "fuzzy": 0,
                "metadata": self.search,
                "toc": metadata_toc(layout),
            }
        )
        resource = self.resources.get(
            "ctdb-metadata-v1",
            Request(
                url=f"{self.base_url}/lookup2.php?{query}",
                max_bytes=MAX_METADATA_BYTES,
                timeout=30,
                minimum_interval=1.0,
            ),
            cancel,
            mode=mode,
            validate=lambda data: parse_candidates(data, layout),
            ttl=7 * 86400,
        )
        cancel.check()
        candidates = ()
        if resource.response.status != 404:
            candidates = parse_candidates(resource.response.body, layout)
        return LookupResult(candidates=candidates, description=resource.description)
