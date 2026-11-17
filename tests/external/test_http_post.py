"""Shared POST transport and credential-safe cache behavior against local HTTP."""

import threading
from collections.abc import Iterator
from contextlib import suppress
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.external.cache import ResponseCache
from openaudiocopy.external.http import (
    HttpxTransport,
    Request,
    Response,
    TransportError,
)
from openaudiocopy.external.resources import FetchMode, ResourceClient


@dataclass
class Exchange:
    address: str = ""
    requests: list[tuple[str, dict[str, str], bytes]] = field(default_factory=list)


@pytest.fixture
def exchange() -> Iterator[Exchange]:
    observed = Exchange()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["Content-Length"]))
            headers = {key.lower(): value for key, value in self.headers.items()}
            observed.requests.append((self.path, headers, body))
            status = 500 if self.path.startswith("/fault") else 200
            payload = (
                b"<Fault>synthetic-password</Fault>" if status == 500 else b"album"
            )
            if self.path.startswith("/redirect"):
                status = int(self.path.removeprefix("/redirect"))
                self.send_response(status)
                self.send_header("Location", observed.address + "/unexpected")
                self.end_headers()
                return

            self.send_response(status)
            if self.path == "/fault-too-large":
                self.send_header("Content-Length", "1000000")
            elif self.path == "/fault-truncated":
                self.send_header("Content-Length", str(len(payload) + 20))
            elif self.path != "/fault-streamed":
                self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            with suppress(BrokenPipeError, ConnectionResetError):
                self.wfile.write(payload)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    observed.address = f"http://127.0.0.1:{server.server_port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield observed
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_post_sends_body_and_headers_without_putting_secrets_in_repr(
    exchange: Exchange,
) -> None:
    request = Request(
        url=exchange.address + "/album",
        max_bytes=100,
        method="POST",
        body=b"<Password>synthetic-password</Password>",
        headers=(
            ("Content-Type", "text/xml; charset=utf-8"),
            ("SOAPAction", '"Album"'),
        ),
    )
    response = HttpxTransport().send(request, CancellationToken())
    assert response == Response(200, b"album")
    assert len(exchange.requests) == 1
    path, headers, body = exchange.requests[0]
    assert path == "/album" and body == request.body
    assert headers["content-type"] == "text/xml; charset=utf-8"
    assert headers["soapaction"] == '"Album"'
    assert headers["accept-encoding"] == "identity"
    assert "synthetic-password" not in repr(request)
    assert "synthetic-password" not in request.storage_key


def test_small_http_500_body_reaches_provider_fault_parser(exchange: Exchange) -> None:
    request = Request(exchange.address + "/fault", 100, method="POST")
    response = HttpxTransport().send(request, CancellationToken())
    assert response == Response(500, b"<Fault>synthetic-password</Fault>")
    assert len(exchange.requests) == 1


@pytest.mark.parametrize(
    "endpoint", ["/fault-too-large", "/fault-truncated", "/fault-streamed"]
)
def test_http_500_body_obeys_declared_and_streamed_limits(
    exchange: Exchange,
    endpoint: str,
) -> None:
    limit = 100 if endpoint == "/fault-truncated" else 10
    request = Request(exchange.address + endpoint, limit, method="POST")
    with pytest.raises(TransportError):
        HttpxTransport().send(request, CancellationToken())
    assert len(exchange.requests) == 1


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_post_redirect_does_not_repeat_or_forward_body(
    exchange: Exchange, status: int
) -> None:
    request = Request(
        exchange.address + f"/redirect{status}",
        100,
        method="POST",
        body=b"<Password>synthetic-password</Password>",
    )
    response = HttpxTransport().send(request, CancellationToken())
    assert response.status == status
    assert len(exchange.requests) == 1
    with pytest.raises(ValueError, match="cannot follow redirects"):
        Request(exchange.address, 100, method="POST", redirect_hosts=("127.0.0.1",))


def test_response_preparation_runs_before_cache_and_status_error(
    exchange: Exchange,
    tmp_path: Path,
) -> None:
    resources = ResourceClient(
        HttpxTransport(), ResponseCache(tmp_path / "responses.db")
    )
    request = Request(
        exchange.address + "/fault",
        100,
        method="POST",
        cache_key="opaque-account-album",
    )
    prepared = []

    def read_fault(response: Response) -> Response:
        prepared.append(response.status)
        if response.status == 500:
            raise ValueError("Provider account rejected")
        return response

    with pytest.raises(ValueError, match="Provider account rejected"):
        resources.get(
            "post-test",
            request,
            CancellationToken(),
            mode=FetchMode.ONLINE,
            validate=lambda _body: None,
            prepare_response=read_fault,
        )
    assert prepared == [500]
    assert (
        resources.cache.load("post-test", request.storage_key, request.max_bytes)
        is None
    )
    assert len(exchange.requests) == 1


def test_post_cache_uses_explicit_account_key_and_sanitized_response(
    exchange: Exchange,
    tmp_path: Path,
) -> None:
    resources = ResourceClient(
        HttpxTransport(), ResponseCache(tmp_path / "responses.db")
    )
    request = Request(
        exchange.address + "/album", 100, method="POST", cache_key="account-one:album"
    )
    transforms = []

    def sanitize(response: Response) -> Response:
        transforms.append(response.status)
        return Response(response.status, b"sanitized album")

    resources.get(
        "post-test",
        request,
        CancellationToken(),
        mode=FetchMode.ONLINE,
        validate=lambda _body: None,
        prepare_response=sanitize,
    )
    cached = resources.cache.load("post-test", request.storage_key, request.max_bytes)
    assert cached is not None and cached.response.body == b"sanitized album"
    offline = resources.get(
        "post-test",
        request,
        CancellationToken(),
        mode=FetchMode.OFFLINE,
        validate=lambda _body: None,
        prepare_response=sanitize,
    )
    assert offline.cached and offline.response.body == b"sanitized album"
    assert transforms == [200, 200]
    assert len(exchange.requests) == 1
    different = Request(request.url, 100, method="POST", cache_key="account-two:album")
    with pytest.raises(TransportError, match="cached"):
        resources.get(
            "post-test",
            different,
            CancellationToken(),
            mode=FetchMode.OFFLINE,
            validate=lambda _body: None,
            prepare_response=sanitize,
        )
    assert len(exchange.requests) == 1
