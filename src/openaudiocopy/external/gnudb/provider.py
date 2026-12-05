"""GNUDB query/read requests and submissions over HTTPS, with the shared cache
and cancellation."""

import re
from urllib.parse import urlencode

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.external.http import Request, TransportError
from openaudiocopy.external.resources import FetchMode, ResourceClient
from openaudiocopy.library.model import DiscRecord
from openaudiocopy.metadata.errors import MetadataConfigurationError, SubmissionRefused
from openaudiocopy.metadata.models import LookupResult, SubmissionReceipt

from .parser import Entry, parse_candidate, read_entry
from .protocol import (
    MAX_RESPONSE_BYTES,
    Match,
    disc_toc,
    parse_matches,
    query_command,
)
from .submission import (
    check_record,
    entry_fields,
    entry_text,
    same_fields,
    submission_answer,
    submission_category,
    submit_request,
)

ENDPOINT = "https://gnudb.gnudb.org/~cddb/cddb.cgi"
MAX_LOOKUP_BYTES = 8 * 1024 * 1024


class GnuDbProvider:
    def __init__(self, client: ResourceClient, email: str = "") -> None:
        self.client = client
        self.email = email.strip()

    def _contact(self, action: str) -> str:
        if len(self.email) > 254 or not re.fullmatch(
            r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}",
            self.email,
        ):
            raise MetadataConfigurationError(
                f"Add a contact email in the GNUDB options (Database Options) "
                f"before {action}."
            )
        return self.email

    def _request(self, command: str, mode: FetchMode) -> Request:
        arguments = {"cmd": command, "proto": "6"}
        cache_key = f"{ENDPOINT}?{urlencode(arguments)}"
        if mode != FetchMode.OFFLINE:
            email = self._contact("searching GNUDB, or choose Work offline")
            name, host = email.rsplit("@", 1)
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

    def check(
        self, record: DiscRecord, *, placeholders: frozenset[str] = frozenset()
    ) -> None:
        check_record(record, placeholders=placeholders)

    def submit(
        self,
        layout: DiscLayout,
        record: DiscRecord,
        cancel: CancellationToken,
        *,
        placeholders: frozenset[str] = frozenset(),
    ) -> SubmissionReceipt:
        """Send the CD information as a new record, or as the next revision of
        GNUDB's record in its category.

        GNUDB asks clients to submit only what the user changed, so a record
        equal to GNUDB's own is refused before anything is sent.
        """
        email = self._contact("submitting to GNUDB")
        check_record(record, placeholders=placeholders)
        category = submission_category(record)
        disc_id = f"{disc_toc(layout).identifier:08x}"

        current = self._current_entry(layout, record, category, disc_id, cancel)
        revision = 0
        if current is not None:
            if same_fields(current.fields, entry_fields(record, layout)):
                raise SubmissionRefused(
                    "GNUDB already has this CD information. "
                    "Change it before submitting."
                )
            revision = current.revision + 1

        text = entry_text(record, layout, revision=revision)
        request = submit_request(text, category=category, disc_id=disc_id, email=email)
        # A submission is never cached or answered from the cache.
        response = self.client.transport.send(request, cancel)
        message = submission_answer(response)
        cancel.check()
        return SubmissionReceipt(f"{category}/{disc_id}", revision, message)

    def _current_entry(
        self,
        layout: DiscLayout,
        record: DiscRecord,
        category: str,
        disc_id: str,
        cancel: CancellationToken,
    ) -> Entry | None:
        """GNUDB's present record of this disc in the category, if it has one.

        GNUDB assigns its own record identifiers, so the record the CD
        information was taken from is preferred over one with the disc ID.
        """
        resource = self.client.get(
            "gnudb-query",
            self._request(query_command(layout), FetchMode.REFRESH),
            cancel,
            mode=FetchMode.REFRESH,
            validate=parse_matches,
            ttl=7 * 86400,
        )
        if resource.response.status == 404:
            raise TransportError("GNUDB lookup endpoint is unavailable")
        matches = [
            match
            for match in parse_matches(resource.response.body)
            if match.category == category
        ]
        taken = {
            identifier.value
            for identifier in record.identifiers
            if identifier.scheme == "gnudb"
        }
        match = next(
            (m for m in matches if f"{m.category}/{m.identifier}" in taken),
            next((m for m in matches if m.identifier == disc_id), None),
        )
        if match is None:
            return None
        return self._read(match, cancel)

    def _read(self, match: Match, cancel: CancellationToken) -> Entry | None:
        command = f"cddb read {match.category} {match.identifier}"
        resource = self.client.get(
            "gnudb-record",
            self._request(command, FetchMode.REFRESH),
            cancel,
            mode=FetchMode.REFRESH,
            validate=lambda data: read_entry(data, match),
            ttl=7 * 86400,
        )
        if resource.response.status == 404:
            raise TransportError("GNUDB record endpoint is unavailable")
        return read_entry(resource.response.body, match)
