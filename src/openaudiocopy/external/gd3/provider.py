"""GD3 lookup summaries, then selected album retrieval through the shared client."""

import hashlib
from collections.abc import Callable

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.core.release import user_agent
from openaudiocopy.external.http import Request
from openaudiocopy.external.resources import FetchMode, ResourceClient
from openaudiocopy.metadata.errors import MetadataConfigurationError
from openaudiocopy.metadata.models import LookupResult, MetadataCandidate

from .parser import AlbumMatch, disc_toc, parse_album, parse_matches
from .soap import (
    ENDPOINT,
    MAX_RESPONSE_BYTES,
    NAMESPACE,
    GD3Credentials,
    prepare_response,
    request_body,
)

# EAC's GD3 requests carry the .NET Framework 4 web-services client agent;
# 4.0.30319.42000 is the version Framework 4.6 and later report. Earlier
# Framework 4 installations report different revisions.
EAC_GD3_USER_AGENT = (
    "Mozilla/4.0 (compatible; MSIE 6.0; "
    "MS Web Services Client Protocol 4.0.30319.42000)"
)


class GD3Provider:
    def __init__(
        self,
        client: ResourceClient,
        credentials: GD3Credentials | None = None,
        *,
        eac_subscription: bool = False,
    ) -> None:
        if type(eac_subscription) is not bool:
            raise ValueError("GD3 subscription choice must be a boolean")
        self.eac_subscription = eac_subscription
        self.client = client
        self.credentials = credentials
        self._matches: dict[str, tuple[AlbumMatch, DiscLayout]] = {}

    def _fetch(
        self,
        operation: str,
        parameters: tuple[tuple[str, str], ...],
        request_id: int,
        cancel: CancellationToken,
        mode: FetchMode,
        validate: Callable[[bytes], object],
    ) -> bytes:
        if self.credentials is None:
            raise MetadataConfigurationError(
                "Sign in with your GD3 web-service username and password."
            )
        account = hashlib.sha256(self.credentials.username.encode("utf-8")).hexdigest()
        selection = hashlib.sha256(repr(parameters).encode("utf-8")).hexdigest()
        # RequestID is a session token, not an album identity. Excluding it keeps
        # already retrieved albums available after another search or a restart.
        access = "gd3-eac" if self.eac_subscription else "gd3"
        cache_key = f"{access}:{account}:{operation}:{selection}"
        request = Request(
            url=ENDPOINT,
            max_bytes=MAX_RESPONSE_BYTES,
            method="POST",
            body=request_body(
                operation,
                parameters,
                self.credentials,
                request_id,
                eac_subscription=self.eac_subscription,
            ),
            headers=(
                ("Content-Type", "text/xml; charset=utf-8"),
                ("SOAPAction", f'"{NAMESPACE}/{operation}"'),
            ),
            cache_key=cache_key,
            minimum_interval=1.0,
            user_agent=EAC_GD3_USER_AGENT if self.eac_subscription else user_agent(),
        )
        resource = self.client.get(
            "gd3-metadata",
            request,
            cancel,
            mode=mode,
            validate=validate,
            prepare_response=prepare_response,
            ttl=365 * 86400,
        )
        if resource.response.status != 200:
            raise ValueError("GD3 metadata service is unavailable.")
        return resource.response.body

    def lookup(
        self,
        layout: DiscLayout,
        cancel: CancellationToken,
        *,
        mode: FetchMode,
    ) -> LookupResult:
        cancel.check()
        self._matches.clear()
        parameters = (("CDID", disc_toc(layout)),)
        data = self._fetch(
            "MatchCDID",
            parameters,
            0,
            cancel,
            mode,
            lambda data: parse_matches(data, layout),
        )
        matches = parse_matches(data, layout)
        cancel.check()
        self._matches = {
            match.candidate.release_id: (match, layout) for match in matches
        }
        return LookupResult(
            candidates=tuple(match.candidate for match in matches),
            description="GD3",
        )

    def details(
        self,
        candidate: MetadataCandidate,
        cancel: CancellationToken,
        *,
        mode: FetchMode,
    ) -> MetadataCandidate:
        cancel.check()
        selection = self._matches.get(candidate.release_id)
        if selection is None or candidate.source != "GD3":
            raise ValueError("Search GD3 again before opening this album.")
        match, layout = selection
        parameters = (("AlbumID", str(match.album_code)), ("LanguageCode", "0"))
        data = self._fetch(
            "RetrieveAlbum",
            parameters,
            match.request_id,
            cancel,
            mode,
            lambda data: parse_album(data, match, layout),
        )
        cancel.check()
        return parse_album(data, match, layout)
