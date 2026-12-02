"""Actual shared HTTP logic with deterministic HTTPX transport responses."""

import threading
import time
from collections.abc import Callable

import httpx
import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.external.http import HttpxTransport, Request, TransportError


def mock_client(
    monkeypatch: pytest.MonkeyPatch, handler: Callable[[httpx.Request], httpx.Response]
) -> None:
    original = httpx.AsyncClient

    def create(
        *,
        timeout: float,
        follow_redirects: bool,
        headers: dict[str, str],
        proxy: httpx.Proxy | None,
    ) -> httpx.AsyncClient:
        # Without a proxy route, requests connect directly.
        assert proxy is None
        return original(
            transport=httpx.MockTransport(handler),
            timeout=timeout,
            follow_redirects=follow_redirects,
            headers=headers,
        )

    monkeypatch.setattr(httpx, "AsyncClient", create)


@pytest.mark.parametrize(
    "target",
    [
        "https://archive.org/file",
        "https://ia1.us.archive.org/file",
        "https://evil.invalid/file",
        "http://archive.org/file",
        "https://user:secret@archive.org/file",
        "https://archive.org:444/file",
    ],
)
def test_redirects_follow_only_explicit_provider_hosts(
    monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        if len(requests) == 1:
            return httpx.Response(307, headers={"Location": target})
        return httpx.Response(200, stream=httpx.ByteStream(b"image"))

    mock_client(monkeypatch, handler)
    request = Request(
        "https://coverartarchive.org/release/example",
        10,
        redirect_hosts=("archive.org", ".archive.org"),
    )
    if target in ("https://archive.org/file", "https://ia1.us.archive.org/file"):
        assert HttpxTransport().send(request, CancellationToken()).body == b"image"
        assert len(requests) == 2
    else:
        with pytest.raises(TransportError):
            HttpxTransport().send(request, CancellationToken())
        assert len(requests) == 1


def test_redirect_loop_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(307, headers={"Location": "https://archive.org/loop"})

    mock_client(monkeypatch, handler)
    with pytest.raises(TransportError, match="redirect"):
        HttpxTransport().send(
            Request("https://archive.org/loop", 10, redirect_hosts=("archive.org",)),
            CancellationToken(),
        )
    assert len(seen) == 6


def test_pacing_is_shared_and_cancel_wait_is_responsive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    times = []

    def handler(_request: httpx.Request) -> httpx.Response:
        times.append(time.monotonic())
        return httpx.Response(200, stream=httpx.ByteStream(b"ok"))

    mock_client(monkeypatch, handler)
    request = Request("https://paced-test.invalid/data", 10, minimum_interval=0.1)
    HttpxTransport().send(request, CancellationToken())
    HttpxTransport().send(request, CancellationToken())
    assert times[1] - times[0] >= 0.09
    token = CancellationToken()
    timer = threading.Timer(0.03, token.cancel)
    timer.start()
    try:
        with pytest.raises(JobCancelled):
            HttpxTransport().send(Request(request.url, 10, minimum_interval=10), token)
        assert len(times) == 2
    finally:
        timer.join()
