"""A forwarding HTTP proxy on loopback that answers from a scripted service.

It never connects onward: forwarded requests become ordinary Request objects
for a service callable, so lookups run through a real proxy hop offline.
CONNECT tunnels are recorded and refused, because tests have no TLS endpoint.
"""

import base64
import threading
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.external.http import Request, Response

type Service = Callable[[Request, CancellationToken], Response]


@dataclass
class ProxiedRequest:
    method: str
    target: str
    authorization: str | None
    body: bytes = field(repr=False)


def basic(username: str, password: str) -> str:
    token = base64.b64encode(f"{username}:{password}".encode()).decode()
    return f"Basic {token}"


class LoopbackProxy:
    def __init__(
        self,
        service: Service | None = None,
        *,
        credentials: tuple[str, str] | None = None,
    ) -> None:
        self.service = service
        self.credentials = credentials
        self.requests: list[ProxiedRequest] = []
        self.port = 0

    @contextmanager
    def running(self) -> Generator[LoopbackProxy]:
        server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.port = server.server_port
        try:
            yield self
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        proxy = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                pass

            def _record(self) -> bool:
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length) if length else b""
                authorization = self.headers.get("Proxy-Authorization")
                proxy.requests.append(
                    ProxiedRequest(self.command, self.path, authorization, body)
                )
                if proxy.credentials is None or authorization == basic(
                    *proxy.credentials
                ):
                    return True

                self.send_response(407)
                self.send_header("Proxy-Authenticate", 'Basic realm="test"')
                self.send_header("Content-Length", "0")
                self.end_headers()
                return False

            def _forward(self) -> None:
                if not self._record():
                    return

                request = proxy.requests[-1]
                content_type = self.headers.get("Content-Type")
                answer = Response(404, b"")
                if proxy.service is not None:
                    answer = proxy.service(
                        Request(
                            request.target,
                            32 * 1024 * 1024,
                            method=self.command,
                            body=request.body,
                            headers=(
                                (("Content-Type", content_type),)
                                if content_type
                                else ()
                            ),
                        ),
                        CancellationToken(),
                    )

                self.send_response(answer.status)
                self.send_header("Content-Length", str(len(answer.body)))
                self.end_headers()
                self.wfile.write(answer.body)

            def do_GET(self) -> None:
                self._forward()

            def do_POST(self) -> None:
                self._forward()

            def do_CONNECT(self) -> None:
                if not self._record():
                    return

                self.send_response(403)
                self.send_header("Content-Length", "0")
                self.end_headers()

        return Handler
