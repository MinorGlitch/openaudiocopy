"""GNUDB query/read requests over HTTPS, with the shared cache and cancellation."""

import re
from urllib.parse import urlencode

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.external.http import Request, TransportError
from openaudiocopy.external.resources import FetchMode, ResourceClient
from openaudiocopy.metadata.errors import MetadataConfigurationError
from openaudiocopy.metadata.models import LookupResult

from .parser import parse_candidate
from .protocol import MAX_RESPONSE_BYTES, parse_matches, query_command

ENDPOINT = "https://gnudb.gnudb.org/~cddb/cddb.cgi"
MAX_LOOKUP_BYTES = 8 * 1024 * 1024


class GnuDbProvider:
    def __init__(self, client: ResourceClient, email: str = "") -> None:
        self.client = client
        self.email = email.strip()

    def _request(self, command: str, mode: FetchMode) -> Request:
        arguments = {"cmd": command, "proto": "6"}
        cache_key = f"{ENDPOINT}?{urlencode(arguments)}"
        if mode != FetchMode.OFFLINE:
            if len(self.email) > 254 or not re.fullmatch(
                r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}",
                self.email,
            ):
                raise MetadataConfigurationError(
                    "Add a contact email in the GNUDB options (Database Options) "
                    "before searching GNUDB, or choose Work offline."
                )
            name, host = self.email.rsplit("@", 1)
            arguments["hello"] = f"{name} {host} OpenAudioCopy 0.1"

        return Request(
            url=f"{ENDPOINT}?{urlencode(arguments)}",
            max_bytes=MAX_RESPONSE_BYTES,
            minimum_interval=1.0,
            cache_key=cache_key,
        )

    def lookup(
        self, layout: DiscLayout, cancel: CancellationToken, *, mode: FetchMode
    ) -> LookupResult:
        resource = self.client.get(
            "gnudb-query",
            self._request(query_command(layout), mode),
            cancel,
            mode=mode,
            validate=parse_matches,
            ttl=7 * 86400,
        )
        if resource.response.status == 404:
            raise TransportError("GNUDB lookup endpoint is unavailable")
        matches = parse_matches(resource.response.body)

        candidates = []
        total_bytes = len(resource.response.body)
        for match in matches:
            cancel.check()
            entry = self.client.get(
                "gnudb-record",
                self._request(f"cddb read {match.category} {match.identifier}", mode),
                cancel,
                mode=mode,
                validate=lambda data, match=match: parse_candidate(data, layout, match),
                ttl=7 * 86400,
            )
            if entry.response.status == 404:
                raise TransportError("GNUDB record endpoint is unavailable")
            total_bytes += len(entry.response.body)
            if total_bytes > MAX_LOOKUP_BYTES:
                raise ValueError("GNUDB lookup exceeds the supported metadata size")
            candidate = parse_candidate(entry.response.body, layout, match)
            if candidate is not None:
                candidates.append(candidate)
        cancel.check()
        return LookupResult(tuple(candidates), resource.description)
