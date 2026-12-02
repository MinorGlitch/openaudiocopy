"""Every request through the configured HTTP proxy, with Basic authentication."""

import threading

import pytest
from support.proxy import LoopbackProxy, basic

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.external.http import (
    PROXY_REFUSED,
    HttpxTransport,
    Request,
    Response,
    TransportError,
)
from openaudiocopy.external.proxy import (
    PASSWORD_NOT_ENTERED,
    ProxyPasswordPrompt,
    ProxyRoute,
    ProxyServer,
)
from openaudiocopy.preferences import Preferences
from openaudiocopy.preferences.network import proxy_server

TARGET = "http://metadata.example/lookup?disc=1"


def service(request: Request, cancel: CancellationToken) -> Response:
    return Response(200, b"proxied " + request.url.encode())


def transport(
    server: ProxyServer, prompt: ProxyPasswordPrompt | None = None
) -> HttpxTransport:
    return HttpxTransport(ProxyRoute(lambda: server, prompt))


def test_requests_are_forwarded_through_the_proxy_without_credentials() -> None:
    with LoopbackProxy(service).running() as proxy:
        server = ProxyServer("127.0.0.1", proxy.port)
        response = transport(server).send(Request(TARGET, 1000), CancellationToken())

    assert response.body == b"proxied " + TARGET.encode()
    assert [(r.method, r.target, r.authorization) for r in proxy.requests] == [
        ("GET", TARGET, None)
    ]


def test_basic_authentication_is_sent_with_the_first_request() -> None:
    with LoopbackProxy(service, credentials=("user", "pass")).running() as proxy:
        server = ProxyServer(
            "127.0.0.1",
            proxy.port,
            username="user",
            password="pass",
            authenticate=True,
        )
        response = transport(server).send(
            Request(TARGET, 1000, method="POST", body=b"query"),
            CancellationToken(),
        )

    assert response.status == 200
    # EAC's own witness for user:pass, from its Base64 encoder.
    assert proxy.requests[0].authorization == "Basic dXNlcjpwYXNz"
    assert proxy.requests[0].body == b"query"


def test_https_requests_tunnel_with_connect_and_credentials() -> None:
    with LoopbackProxy(credentials=("user", "pass")).running() as proxy:
        server = ProxyServer(
            "127.0.0.1",
            proxy.port,
            username="user",
            password="pass",
            authenticate=True,
        )
        with pytest.raises(TransportError, match="Proxy connection failed"):
            transport(server).send(
                Request("https://metadata.example/lookup", 1000),
                CancellationToken(),
            )

    assert [(r.method, r.target) for r in proxy.requests] == [
        ("CONNECT", "metadata.example:443")
    ]
    assert proxy.requests[0].authorization == basic("user", "pass")


def test_a_refused_password_is_reported_and_asked_for_again() -> None:
    answers = iter(["wrong", "pass"])
    asked: list[str] = []

    def prompt(server: ProxyServer, cancel: CancellationToken) -> str | None:
        asked.append(server.username)
        return next(answers)

    with LoopbackProxy(service, credentials=("user", "pass")).running() as proxy:
        server = ProxyServer("127.0.0.1", proxy.port, "user", authenticate=True)
        client = transport(server, prompt)
        with pytest.raises(TransportError, match=PROXY_REFUSED):
            client.send(Request(TARGET, 1000), CancellationToken())
        response = client.send(Request(TARGET, 1000), CancellationToken())
        client.send(Request(TARGET, 1000), CancellationToken())

    assert response.status == 200
    assert asked == ["user", "user"]
    assert [r.authorization for r in proxy.requests] == [
        basic("user", "wrong"),
        basic("user", "pass"),
        basic("user", "pass"),
    ]


def test_an_empty_saved_password_is_asked_for_once_per_session() -> None:
    asked: list[ProxyServer] = []

    def prompt(server: ProxyServer, cancel: CancellationToken) -> str | None:
        asked.append(server)
        return "pass"

    with LoopbackProxy(service, credentials=("user", "pass")).running() as proxy:
        server = ProxyServer("127.0.0.1", proxy.port, "user", authenticate=True)
        client = transport(server, prompt)
        for _ in range(3):
            client.send(Request(TARGET, 1000), CancellationToken())

    assert len(asked) == 1
    assert all(r.authorization == basic("user", "pass") for r in proxy.requests)


def test_a_cancelled_prompt_fails_the_request_before_it_is_sent() -> None:
    answers: list[str | None] = [None, "pass"]

    def prompt(server: ProxyServer, cancel: CancellationToken) -> str | None:
        return answers.pop(0)

    with LoopbackProxy(service, credentials=("user", "pass")).running() as proxy:
        server = ProxyServer("127.0.0.1", proxy.port, "user", authenticate=True)
        client = transport(server, prompt)
        with pytest.raises(TransportError) as failure:
            client.send(Request(TARGET, 1000), CancellationToken())
        assert not proxy.requests

        # The next request asks again.
        assert client.send(Request(TARGET, 1000), CancellationToken()).status == 200

    assert str(failure.value) == PASSWORD_NOT_ENTERED


def test_requests_waiting_on_an_open_prompt_share_its_answer() -> None:
    opened = threading.Event()
    release = threading.Event()
    asked: list[str] = []
    results: list[ProxyServer | None] = []
    server = ProxyServer("proxy.invalid", 3128, "user", authenticate=True)

    def prompt(server: ProxyServer, cancel: CancellationToken) -> str | None:
        asked.append(server.username)
        opened.set()
        release.wait(5)
        return "shared"

    route = ProxyRoute(lambda: server, prompt)
    first = threading.Thread(
        target=lambda: results.append(route.resolve(CancellationToken()))
    )
    first.start()
    assert opened.wait(5)
    second = threading.Thread(
        target=lambda: results.append(route.resolve(CancellationToken()))
    )
    second.start()
    release.set()
    first.join(5)
    second.join(5)

    assert asked == ["user"]
    assert [result.password if result else None for result in results] == [
        "shared",
        "shared",
    ]


def test_a_cancelled_request_stops_waiting_for_another_open_prompt() -> None:
    opened = threading.Event()
    release = threading.Event()
    server = ProxyServer("proxy.invalid", 3128, "user", authenticate=True)

    def prompt(server: ProxyServer, cancel: CancellationToken) -> str | None:
        opened.set()
        release.wait(5)
        return "pass"

    route = ProxyRoute(lambda: server, prompt)
    first = threading.Thread(target=lambda: route.resolve(CancellationToken()))
    first.start()
    assert opened.wait(5)
    cancel = CancellationToken()
    timer = threading.Timer(0.1, cancel.cancel)
    timer.start()

    try:
        with pytest.raises(JobCancelled):
            route.resolve(cancel)
    finally:
        release.set()
        timer.join()
        first.join(5)


def test_incomplete_settings_fail_with_a_pointer_to_database_options() -> None:
    settings = Preferences()
    settings.update({"network/proxy/enabled": True})
    route = ProxyRoute(lambda: proxy_server(settings.snapshot))

    with pytest.raises(TransportError, match="Database Options"):
        HttpxTransport(route).send(Request(TARGET, 100), CancellationToken())


def test_without_a_prompt_an_empty_password_is_a_clear_failure() -> None:
    server = ProxyServer("proxy.invalid", 3128, "user", authenticate=True)

    with pytest.raises(TransportError, match="Database Options"):
        ProxyRoute(lambda: server).resolve(CancellationToken())


@pytest.mark.parametrize(
    ("host", "port", "username", "message"),
    [
        ("", 8080, "", "host name or address"),
        ("proxy.example:8080", 8080, "", "port separately"),
        ("http://proxy.example", 8080, "", "host name or address"),
        ("proxy.example", 0, "", "between 1 and 65535"),
        ("proxy.example", 65536, "", "between 1 and 65535"),
        ("proxy.example", 8080, "", "username"),
        ("proxy.example", 8080, "domain:user", "colon"),
    ],
)
def test_proxy_server_settings_are_validated(
    host: str, port: int, username: str, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        ProxyServer(host, port, username, authenticate=True)


def test_ipv6_and_named_proxies_have_http_urls() -> None:
    assert ProxyServer("::1", 3128).url == "http://[::1]:3128"
    assert ProxyServer("[::1]", 3128).url == "http://[::1]:3128"
    assert ProxyServer("proxy.example", 8080).url == "http://proxy.example:8080"
    assert "secret" not in repr(ProxyServer("p", 1, "u", "secret", True))


def test_saved_settings_select_the_proxy_only_when_it_is_enabled() -> None:
    settings = Preferences()
    settings.update(
        {
            "network/proxy/host": "proxy.example",
            "network/proxy/port": 3128,
            "network/proxy/username": "user",
            "network/proxy/password": "saved",
        }
    )

    assert proxy_server(settings.snapshot) is None

    settings.update({"network/proxy/enabled": True})

    assert proxy_server(settings.snapshot) == ProxyServer("proxy.example", 3128)

    settings.update({"network/proxy/authentication": True})

    assert proxy_server(settings.snapshot) == ProxyServer(
        "proxy.example", 3128, "user", "saved", True
    )
