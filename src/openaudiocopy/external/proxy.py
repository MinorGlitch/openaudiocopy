"""The proxy server every web request uses, and its session-only password.

OAC supports HTTP proxies: the connection to the proxy is plain HTTP. HTTP
requests are forwarded and HTTPS requests tunnel through CONNECT, so TLS still
runs end to end. Authentication is HTTP Basic, sent with every request rather
than after a challenge, as EAC sends it.
"""

import ipaddress
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from threading import Lock

from openaudiocopy.core.control import CancellationToken

from .http import ProxyConfigurationError

PASSWORD_NOT_ENTERED = (
    "The proxy password was not entered, so the request was not sent. "
    "Try again to enter it, or set it in Database Options → Proxy."
)


def _host_for_url(host: str) -> str:
    try:
        address = ipaddress.ip_address(host.removeprefix("[").removesuffix("]"))
    except ValueError:
        return host

    return f"[{address}]" if address.version == 6 else str(address)


@dataclass(frozen=True, slots=True)
class ProxyServer:
    host: str
    port: int
    username: str = ""
    password: str = field(default="", repr=False)
    authenticate: bool = False

    def __post_init__(self) -> None:
        host = self.host.removeprefix("[").removesuffix("]")
        if (
            not host
            or len(host) > 253
            or not host.isprintable()
            or any(c.isspace() or c in "/\\@?#%'\";,~" for c in host)
        ):
            raise ValueError("Enter the proxy server's host name or address")

        if ":" in host:
            try:
                ipaddress.IPv6Address(host)
            except ValueError as error:
                raise ValueError(
                    "Enter the proxy port separately from the server"
                ) from error

        if type(self.port) is not int or not 1 <= self.port <= 65535:
            raise ValueError("The proxy port must be between 1 and 65535")

        if self.authenticate:
            if not self.username:
                raise ValueError("Enter the proxy username")

            # Basic authentication separates the username with a colon.
            if ":" in self.username or not self.username.isprintable():
                raise ValueError("A proxy username cannot contain a colon")

        if not isinstance(self.password, str) or "\0" in self.password:
            raise ValueError("Invalid proxy password")

    @property
    def url(self) -> str:
        return f"http://{_host_for_url(self.host)}:{self.port}"

    @property
    def needs_password(self) -> bool:
        return self.authenticate and not self.password


type ProxyPasswordPrompt = Callable[[ProxyServer, CancellationToken], str | None]


class ProxyRoute:
    """Resolve the configured proxy for each request, asking once for a password.

    With authentication on and no saved password, the first request asks
    through the prompt. The entered password lasts for this object's lifetime
    and is never saved. Requests waiting while the prompt is open share its
    answer; a later request asks again after a cancelled prompt.
    """

    def __init__(
        self,
        server: Callable[[], ProxyServer | None],
        prompt: ProxyPasswordPrompt | None = None,
    ) -> None:
        self._server = server
        self._prompt = prompt
        self._lock = Lock()
        self._prompting = Lock()
        self._session: tuple[tuple[str, int, str], str] | None = None
        self._prompts = 0
        self._last_prompt_declined = False

    def resolve(self, cancel: CancellationToken) -> ProxyServer | None:
        try:
            server = self._server()
        except ValueError as error:
            raise ProxyConfigurationError(
                f"Check the proxy settings in Database Options: {error}"
            ) from error

        if server is None or not server.needs_password:
            return server

        identity = (server.host, server.port, server.username)
        with self._lock:
            password = self._session_password(identity)
            prompts = self._prompts

        if password is not None:
            return replace(server, password=password)

        while not self._prompting.acquire(timeout=0.05):
            cancel.check()

        try:
            return self._ask(server, identity, prompts, cancel)
        finally:
            self._prompting.release()

    def forget_password(self) -> None:
        with self._lock:
            self._session = None

    def _session_password(self, identity: tuple[str, int, str]) -> str | None:
        if self._session is None or self._session[0] != identity:
            return None

        return self._session[1]

    def _ask(
        self,
        server: ProxyServer,
        identity: tuple[str, int, str],
        prompts: int,
        cancel: CancellationToken,
    ) -> ProxyServer:
        with self._lock:
            password = self._session_password(identity)
            answered_while_waiting = self._prompts != prompts
            declined = self._last_prompt_declined

        if password is not None:
            return replace(server, password=password)

        if answered_while_waiting and declined:
            raise ProxyConfigurationError(PASSWORD_NOT_ENTERED)

        if self._prompt is None:
            raise ProxyConfigurationError(
                "Enter the proxy password in Database Options → Proxy"
            )

        password = self._prompt(server, cancel)

        with self._lock:
            self._prompts += 1
            self._last_prompt_declined = password is None
            if password is not None:
                self._session = (identity, password)

        cancel.check()

        if password is None:
            raise ProxyConfigurationError(PASSWORD_NOT_ENTERED)

        return replace(server, password=password)
