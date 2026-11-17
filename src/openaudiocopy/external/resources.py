"""Shared retrieval policy; each provider validates its bytes before caching."""

import sqlite3
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from enum import StrEnum

from openaudiocopy.core.control import CancellationToken

from .cache import CachedResponse, ResponseCache
from .http import HttpTransport, Request, Response, TransportError


class FetchMode(StrEnum):
    ONLINE = "online"
    OFFLINE = "offline"
    REFRESH = "refresh"


@dataclass(frozen=True, slots=True)
class Resource:
    response: Response
    cached: bool
    stale: bool
    stored_at: float

    @property
    def description(self) -> str:
        if self.stale:
            return "expired cache, explicitly used offline"
        return "local cache" if self.cached else "online response"


class ResourceClient:
    def __init__(
        self,
        transport: HttpTransport,
        cache: ResponseCache,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.transport = transport
        self.cache = cache
        self.clock = clock

    def get(
        self,
        namespace: str,
        request: Request,
        cancel: CancellationToken,
        *,
        mode: FetchMode,
        validate: Callable[[bytes], object],
        ttl: float = 86400,
        prepare_response: Callable[[Response], Response] | None = None,
    ) -> Resource:
        cancel.check()
        now = self.clock()
        entry = None
        # A disposable cache failure cannot prevent an online query.
        with suppress(OSError, sqlite3.Error):
            entry = self.cache.load(namespace, request.storage_key, request.max_bytes)
        if entry is not None:
            try:
                if prepare_response is not None:
                    entry = CachedResponse(
                        prepare_response(entry.response), entry.stored_at
                    )
                if entry.response.status == 200:
                    validate(entry.response.body)
            except ValueError:
                entry = None
        if entry is not None and mode != FetchMode.REFRESH:
            age = now - entry.stored_at
            lifetime = ttl if entry.response.status == 200 else min(ttl, 3600)
            stale = not 0 <= age < lifetime
            if not stale or mode == FetchMode.OFFLINE:
                cancel.check()
                return Resource(entry.response, True, stale, entry.stored_at)
        if mode == FetchMode.OFFLINE:
            raise TransportError("No usable cached response; online lookup is disabled")

        response = self.transport.send(request, cancel)
        cancel.check()
        if len(response.body) > request.max_bytes:
            raise ValueError("Response exceeds the provider's size limit")
        if prepare_response is not None:
            response = prepare_response(response)
        if response.status == 200:
            validate(response.body)
        elif response.status != 404:
            raise TransportError(f"Service returned HTTP {response.status}")
        cancel.check()
        stored = self.clock()
        with suppress(OSError, sqlite3.Error):
            self.cache.save(
                namespace, request.storage_key, CachedResponse(response, stored)
            )
        cancel.check()
        return Resource(response, False, False, stored)
