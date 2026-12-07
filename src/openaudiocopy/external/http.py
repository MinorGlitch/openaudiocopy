"""Bounded HTTP byte transport. Provider formats and caching live elsewhere."""

import asyncio
import math
import time
from dataclasses import dataclass, field
from hashlib import sha256
from threading import Lock
from typing import TYPE_CHECKING, NoReturn, Protocol
from urllib.parse import urljoin, urlsplit

import httpx

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.release import user_agent

from .dns import HttpEventLoop

if TYPE_CHECKING:
    from .proxy import ProxyRoute, ProxyServer

PROXY_REFUSED = "The proxy server refused the proxy username or password"
# Headers a provider may set: content types, GD3's SOAP action and the fields
# of a GNUDB submission.
PROVIDER_HEADERS = frozenset(
    (
        "content-type",
        "soapaction",
        "category",
        "discid",
        "user-email",
        "submit-mode",
        "charset",
    )
)


class TransportError(Exception):
    """The request did not yield a complete, usable HTTP response."""


class ProxyConfigurationError(TransportError):
    """The proxy settings or password stopped a request; the message says what
    the user can do."""


@dataclass(frozen=True, slots=True)
class Request:
    url: str
    max_bytes: int
    timeout: float = 15.0
    user_agent: str = field(default_factory=user_agent)
    minimum_interval: float = 0.0
    redirect_hosts: tuple[str, ...] = ()
    method: str = "GET"
    body: bytes = field(default=b"", repr=False)
    headers: tuple[tuple[str, str], ...] = field(default=(), repr=False)
    cache_key: str | None = None

    @property
    def storage_key(self) -> str:
        if self.cache_key is not None:
            return self.cache_key
        if self.method == "GET":
            return self.url
        return f"{self.method} {self.url} {sha256(self.body).hexdigest()}"

    def __post_init__(self) -> None:
        if self.method not in ("GET", "POST"):
            raise ValueError("Unsupported HTTP method")
        if not isinstance(self.body, bytes) or len(self.body) > 1024 * 1024:
            raise ValueError("Invalid HTTP request body")
        if self.method == "GET" and self.body:
            raise ValueError("GET requests cannot contain a body")
        if self.method == "POST" and self.redirect_hosts:
            raise ValueError("POST requests cannot follow redirects")
        for name, value in self.headers:
            if name.lower() not in PROVIDER_HEADERS:
                raise ValueError("Unsupported provider request header")
            if not value.isascii() or any(ord(c) < 32 or ord(c) == 127 for c in value):
                raise ValueError("Invalid provider request header")
        if self.cache_key is not None and (
            not self.cache_key or len(self.cache_key) > 4096
        ):
            raise ValueError("Invalid resource cache key")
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
    def send(self, request: Request, cancel: CancellationToken) -> Response: ...


class HttpxTransport:
    """Synchronous worker boundary around cancellable asynchronous socket I/O.

    Each operation owns its client and closes it on success, failure or cancel.
    Redirects require an explicit host policy. No decompression or automatic retries.
    Every request uses the proxy route's server when one is configured; without
    one, httpx's standard proxy environment variables still apply.
    """

    _rate_lock = Lock()
    _last_request: dict[str, float] = {}

    def __init__(self, proxy: ProxyRoute | None = None) -> None:
        self.proxy = proxy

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

    def send(self, request: Request, cancel: CancellationToken) -> Response:
        cancel.check()
        proxy = self.proxy.resolve(cancel) if self.proxy is not None else None

        try:
            return asyncio.run(
                self._run(request, proxy, cancel), loop_factory=HttpEventLoop
            )
        except httpx.ProxyError as error:
            cancel.check()
            # An HTTPS tunnel reports the proxy's refusal of CONNECT here.
            if "407" in str(error):
                self._proxy_refused()
            raise TransportError(f"Proxy connection failed: {error}") from error
        except (httpx.HTTPError, TimeoutError, OSError) as error:
            cancel.check()
            raise TransportError(f"HTTP request failed: {error}") from error

    def _proxy_refused(self) -> NoReturn:
        # Ask again next time rather than repeat a password the proxy refused.
        if self.proxy is not None:
            self.proxy.forget_password()

        raise ProxyConfigurationError(PROXY_REFUSED)

    async def _run(
        self,
        request: Request,
        proxy: ProxyServer | None,
        cancel: CancellationToken,
    ) -> Response:
        async with asyncio.timeout(request.timeout):
            task = asyncio.create_task(self._download(request, proxy))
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

    async def _download(self, request: Request, proxy: ProxyServer | None) -> Response:
        async with httpx.AsyncClient(
            timeout=min(request.timeout, 5.0),
            follow_redirects=False,
            headers={
                "User-Agent": request.user_agent,
                "Accept-Encoding": "identity",
            },
            proxy=_httpx_proxy(proxy),
        ) as client:
            url = request.url
            for redirects in range(6):
                await self._pace(url, request.minimum_interval)
                async with client.stream(
                    request.method,
                    url,
                    content=request.body,
                    headers=dict(request.headers),
                ) as response:
                    if proxy is not None and response.status_code == 407:
                        self._proxy_refused()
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
        if response.status_code not in (200, 500):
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


def _httpx_proxy(server: ProxyServer | None) -> httpx.Proxy | None:
    if server is None:
        return None

    if server.authenticate:
        return httpx.Proxy(server.url, auth=(server.username, server.password))

    return httpx.Proxy(server.url)
