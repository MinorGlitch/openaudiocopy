"""Bounded HTTP byte transport. Provider formats and caching live elsewhere."""

import asyncio
import math
import time
from dataclasses import dataclass
from threading import Lock
from typing import Protocol
from urllib.parse import urljoin, urlsplit

import httpx

from openaudiocopy.core.control import CancellationToken

from .dns import HttpEventLoop


class TransportError(Exception):
    """The request did not yield a complete, usable HTTP response."""


@dataclass(frozen=True, slots=True)
class Request:
    url: str
    max_bytes: int
    timeout: float = 15.0
    user_agent: str = "OpenAudioCopy/0.1"
    minimum_interval: float = 0.0
    redirect_hosts: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        url = urlsplit(self.url)
        if (
            url.scheme not in ("https", "http")
            or not url.hostname
            or url.username is not None
            or url.password is not None
            or url.fragment
        ):
            raise ValueError("Expected an HTTP URL without credentials or fragment")
        if not 1 <= self.max_bytes <= 32 * 1024 * 1024:
            raise ValueError("Invalid response size limit")
        if not math.isfinite(self.timeout) or not 0 < self.timeout <= 120:
            raise ValueError("Invalid request deadline")
        if (
            not self.user_agent
            or len(self.user_agent) > 512
            or not self.user_agent.isascii()
            or any(ord(c) < 32 or ord(c) == 127 for c in self.user_agent)
        ):
            raise ValueError("Invalid HTTP User-Agent")
        if (
            not math.isfinite(self.minimum_interval)
            or not 0 <= self.minimum_interval <= 60
        ):
            raise ValueError("Invalid HTTP request interval")


@dataclass(frozen=True, slots=True)
class Response:
    status: int
    body: bytes


class HttpTransport(Protocol):
    def get(self, request: Request, cancel: CancellationToken) -> Response: ...


class HttpxTransport:
    """Synchronous worker boundary around cancellable asynchronous socket I/O.

    Each operation owns its client and closes it on success, failure or cancel.
    Redirects require an explicit host policy. No decompression or automatic retries.
    """

    _rate_lock = Lock()
    _last_request: dict[str, float] = {}

    async def _pace(self, url: str, interval: float) -> None:
        if not interval:
            return
        host = urlsplit(url).netloc
        while True:
            with self._rate_lock:
                now = time.monotonic()
                remaining = self._last_request.get(host, -interval) + interval - now
                if remaining <= 0:
                    self._last_request[host] = now
                    return
            await asyncio.sleep(min(remaining, 0.05))

    def get(self, request: Request, cancel: CancellationToken) -> Response:
        cancel.check()
        try:
            return asyncio.run(self._run(request, cancel), loop_factory=HttpEventLoop)
        except (httpx.HTTPError, TimeoutError, OSError) as error:
            cancel.check()
            raise TransportError(f"HTTP request failed: {error}") from error

    async def _run(self, request: Request, cancel: CancellationToken) -> Response:
        async with asyncio.timeout(request.timeout):
            task = asyncio.create_task(self._download(request))
            try:
                while not task.done():
                    cancel.check()
                    await asyncio.wait((task,), timeout=0.05)
                cancel.check()
                return task.result()
            finally:
                if not task.done():
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def _download(self, request: Request) -> Response:
        async with httpx.AsyncClient(
            timeout=min(request.timeout, 5.0),
            follow_redirects=False,
            headers={
                "User-Agent": request.user_agent,
                "Accept-Encoding": "identity",
            },
        ) as client:
            url = request.url
            for redirects in range(6):
                await self._pace(url, request.minimum_interval)
                async with client.stream("GET", url) as response:
                    if request.redirect_hosts and response.status_code in (
                        301,
                        302,
                        303,
                        307,
                        308,
                    ):
                        location = response.headers.get("location")
                        if not location or redirects == 5:
                            raise TransportError("Invalid or excessive HTTP redirects")
                        target = urljoin(url, location)
                        parsed = urlsplit(target)
                        host = parsed.hostname or ""
                        if (
                            parsed.scheme != "https"
                            or parsed.username is not None
                            or parsed.password is not None
                            or parsed.port not in (None, 443)
                            or not any(
                                host == allowed
                                or (allowed.startswith(".") and host.endswith(allowed))
                                for allowed in request.redirect_hosts
                            )
                        ):
                            raise TransportError(
                                "HTTP redirect outside provider policy"
                            )
                        url = target
                        continue
                    return await self._body(response, request.max_bytes)
        raise TransportError("HTTP redirect limit exceeded")

    @staticmethod
    async def _body(response: httpx.Response, max_bytes: int) -> Response:
        if response.status_code != 200:
            return Response(status=response.status_code, body=b"")
        if response.headers.get("content-encoding", "identity") != "identity":
            raise TransportError("Unexpected compressed HTTP response")
        length = response.headers.get("content-length")
        if length is not None and (not length.isdecimal() or int(length) > max_bytes):
            raise TransportError("Invalid or excessive response length")
        body = bytearray()
        async for chunk in response.aiter_raw():
            if len(body) + len(chunk) > max_bytes:
                raise TransportError("HTTP response exceeds the size limit")
            body.extend(chunk)
        if length is not None and len(body) != int(length):
            raise TransportError("Truncated HTTP response")
        return Response(status=response.status_code, body=bytes(body))
