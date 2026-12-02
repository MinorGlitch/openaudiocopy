"""Metadata lookups through a loopback proxy, from the provider to the main window."""

from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot
from support.accuraterip_metadata import AccurateRipMetadataService
from support.outputs import image_drive
from support.proxy import LoopbackProxy, basic

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.demo.services import DemoTransport
from openaudiocopy.external.accuraterip.metadata import (
    METADATA_URL,
    AccurateRipMetadataProvider,
)
from openaudiocopy.external.cache import ResponseCache
from openaudiocopy.external.http import HttpxTransport
from openaudiocopy.external.proxy import PASSWORD_NOT_ENTERED, ProxyRoute, ProxyServer
from openaudiocopy.external.resources import FetchMode, ResourceClient
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.proxy_password import ProxyPasswordDialog
from openaudiocopy.ui.workflows.metadata import MetadataDialog


@pytest.mark.parametrize("credentials", [None, ("user", "pass")])
def test_a_provider_lookup_goes_through_the_proxy(
    tmp_path: Path, credentials: tuple[str, str] | None
) -> None:
    proxy = LoopbackProxy(AccurateRipMetadataService(), credentials=credentials)

    with proxy.running():
        server = ProxyServer(
            "127.0.0.1",
            proxy.port,
            username=credentials[0] if credentials else "",
            password=credentials[1] if credentials else "",
            authenticate=credentials is not None,
        )
        resources = ResourceClient(
            HttpxTransport(ProxyRoute(lambda: server)),
            ResponseCache(tmp_path / "responses.sqlite3"),
        )
        result = AccurateRipMetadataProvider(resources).lookup(
            image_drive().layout, CancellationToken(), mode=FetchMode.ONLINE
        )

    assert result.candidates[0].record.metadata.title == "Example album"
    assert [(r.method, r.target) for r in proxy.requests] == [("POST", METADATA_URL)]
    expected = basic(*credentials) if credentials else None
    assert proxy.requests[0].authorization == expected


def proxied_window(qtbot: QtBot, tmp_path: Path, port: int) -> MainWindow:
    settings = Preferences(tmp_path / "current.cfg")
    settings.update(
        {
            "metadata/provider/name": "accuraterip",
            "network/proxy/enabled": True,
            "network/proxy/host": "127.0.0.1",
            "network/proxy/port": port,
            "network/proxy/authentication": True,
            "network/proxy/username": "user",
        }
    )
    window = MainWindow(settings=settings, library_path=tmp_path / "library.sqlite3")
    qtbot.addWidget(window)
    window.controller.load_drive(image_drive())
    return window


def password_dialog(qtbot: QtBot, window: MainWindow) -> ProxyPasswordDialog:
    prompt = window.controller.proxy_password_prompt
    qtbot.waitUntil(lambda: prompt.dialog is not None)
    assert prompt.dialog is not None
    assert prompt.dialog.windowTitle() == "Proxy Authentication"
    return prompt.dialog


def test_the_main_window_asks_for_the_proxy_password_once_per_session(
    qtbot: QtBot, tmp_path: Path
) -> None:
    proxy = LoopbackProxy(AccurateRipMetadataService(), credentials=("user", "pass"))

    with proxy.running():
        window = proxied_window(qtbot, tmp_path, proxy.port)
        window.controller.execute("get_metadata")
        lookup = window.active_dialog
        assert isinstance(lookup, MetadataDialog)
        prompt = password_dialog(qtbot, window)
        prompt.password.setText("pass")
        prompt.accept()
        qtbot.waitUntil(lambda: not lookup.busy)
        assert lookup.candidates, lookup.status.text()
        lookup.reject()

        # The session keeps the password; a refreshed lookup does not ask.
        window.controller.resources.cache.path.unlink()
        window.controller.execute("get_metadata")
        again = window.active_dialog
        assert isinstance(again, MetadataDialog)
        qtbot.waitUntil(lambda: not again.busy)
        assert again.candidates
        assert window.controller.proxy_password_prompt.dialog is None
        again.reject()

    assert [r.authorization for r in proxy.requests] == [basic("user", "pass")] * 2
    # The entered password is for this session only.
    settings_path = window.controller.settings.path
    assert settings_path is not None
    assert Preferences(settings_path).get("network/proxy/password") == ""
    assert 'password = ""' in settings_path.read_text()


def test_a_cancelled_password_prompt_fails_the_lookup_with_its_reason(
    qtbot: QtBot, tmp_path: Path
) -> None:
    proxy = LoopbackProxy(AccurateRipMetadataService(), credentials=("user", "pass"))

    with proxy.running():
        window = proxied_window(qtbot, tmp_path, proxy.port)
        window.controller.execute("get_metadata")
        lookup = window.active_dialog
        assert isinstance(lookup, MetadataDialog)
        password_dialog(qtbot, window).reject()
        qtbot.waitUntil(lambda: not lookup.busy)

    assert not lookup.candidates
    assert lookup.status.text() == PASSWORD_NOT_ENTERED
    assert not proxy.requests
    lookup.reject()


def test_closing_the_lookup_withdraws_its_password_prompt(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window = proxied_window(qtbot, tmp_path, 9)
    window.controller.execute("get_metadata")
    lookup = window.active_dialog
    assert isinstance(lookup, MetadataDialog)
    password_dialog(qtbot, window)
    lookup.reject()

    qtbot.waitUntil(lambda: window.controller.proxy_password_prompt.dialog is None)


def test_the_virtual_workspace_keeps_its_closed_transport_without_a_proxy(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def network_forbidden(*_args: object, **_kwargs: object) -> None:
        pytest.fail("The virtual workspace attempted a real HTTP request")

    monkeypatch.setattr(HttpxTransport, "send", network_forbidden)
    window = proxied_window(qtbot, tmp_path, 9)
    controller = window.controller
    assert isinstance(controller.resources.transport, HttpxTransport)
    assert controller.resources.transport.proxy is controller.proxy

    controller.load_virtual("quick")
    assert isinstance(controller.resources.transport, DemoTransport)
    controller.select_metadata_provider("musicbrainz")
    controller.execute("get_metadata")
    lookup = window.active_dialog
    assert isinstance(lookup, MetadataDialog)
    qtbot.waitUntil(lambda: not lookup.busy, timeout=5000)
    assert lookup.candidates
    assert controller.proxy_password_prompt.dialog is None
    lookup.reject()

    controller.clear_disc()
    assert controller.resources.transport.proxy is controller.proxy
