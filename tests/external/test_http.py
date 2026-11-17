"""Actual HTTP I/O against a deterministic loopback server."""

import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.external.http import HttpxTransport, Request, TransportError


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass

    def do_GET(self) -> None:
        try:
            if self.path == "/redirect":
                self.send_response(302)
                self.send_header("Location", "/ok")
                self.end_headers()
                return
            if self.path == "/absent":
                self.send_response(404)
                self.end_headers()
                return
            if self.path == "/headers-wait":
                time.sleep(1)
            self.send_response(200)
            if self.path == "/gzip":
                self.send_header("Content-Encoding", "gzip")
            if self.path == "/too-large":
                self.send_header("Content-Length", "10000000")
            if self.path == "/truncated":
                self.send_header("Content-Length", "100")
            self.end_headers()
            if self.path in ("/slow", "/drip"):
                for _ in range(20):
                    self.wfile.write(b"x")
                    self.wfile.flush()
                    time.sleep(0.1)
            else:
                self.wfile.write(b"abc")
        except BrokenPipeError, ConnectionResetError:
            pass


@pytest.fixture
def server() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_http_status_and_redirect_policy(server: str) -> None:
    transport = HttpxTransport()
    assert (
        transport.send(Request(server + "/ok", 100), CancellationToken()).body == b"abc"
    )
    assert (
        transport.send(Request(server + "/absent", 100), CancellationToken()).status
        == 404
    )
    assert (
        transport.send(Request(server + "/redirect", 100), CancellationToken()).status
        == 302
    )


@pytest.mark.parametrize("endpoint", ["/too-large", "/truncated", "/gzip"])
def test_http_rejects_unusable_bodies(server: str, endpoint: str) -> None:
    with pytest.raises(TransportError):
        HttpxTransport().send(Request(server + endpoint, 10), CancellationToken())


def test_streaming_body_limit_and_total_deadline(server: str) -> None:
    with pytest.raises(TransportError):
        HttpxTransport().send(Request(server + "/drip", 2), CancellationToken())
    start = time.monotonic()
    with pytest.raises(TransportError):
        HttpxTransport().send(
            Request(server + "/drip", 100, timeout=0.25), CancellationToken()
        )
    assert time.monotonic() - start < 1


@pytest.mark.parametrize("endpoint", ["/headers-wait", "/slow"])
def test_cancellation_interrupts_headers_and_body(server: str, endpoint: str) -> None:
    cancel = CancellationToken()
    timer = threading.Timer(0.15, cancel.cancel)
    timer.start()
    start = time.monotonic()
    try:
        with pytest.raises(JobCancelled):
            HttpxTransport().send(Request(server + endpoint, 100), cancel)
        assert time.monotonic() - start < 0.8
    finally:
        timer.join()
