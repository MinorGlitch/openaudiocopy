"""Translate saved proxy settings into the server every web request uses."""

from openaudiocopy.external.proxy import ProxyServer

from .model import SettingsSnapshot


def proxy_server(snapshot: SettingsSnapshot) -> ProxyServer | None:
    """The configured proxy, or None when web requests go directly.

    Raises ValueError for an enabled proxy whose settings are incomplete.
    """
    if not snapshot.get("network/proxy/enabled"):
        return None

    authenticate = bool(snapshot.get("network/proxy/authentication"))

    return ProxyServer(
        host=str(snapshot.get("network/proxy/host")).strip(),
        port=int(snapshot.get("network/proxy/port")),
        username=str(snapshot.get("network/proxy/username")) if authenticate else "",
        password=str(snapshot.get("network/proxy/password")) if authenticate else "",
        authenticate=authenticate,
    )
