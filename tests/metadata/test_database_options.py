"""Database Options (F12): provider, proxy and export pages, as in EAC 1.8."""

from pathlib import Path

import pytest
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QSpinBox,
    QWidget,
)
from pytestqt.qtbot import QtBot
from support.metadata_ui import window_for

from openaudiocopy.library.export_lines import DEFAULT_EXPORT_LINE
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.settings import SettingsDialog
from openaudiocopy.ui.settings.database import ProviderPage
from openaudiocopy.ui.settings.provider_options import ProviderOptionsDialog

EAC_EXPORT_TOKENS = [
    "%title%",
    "%artist%",
    "%tracknr%",
    "%tracklen%",
    "%composer%",
    "%albumtitle%",
    "%albumartist%",
    "%albumcomposer%",
    "%albuminterpret%",
    "%year%",
    "%genre%",
    "%comment%",
    "%numtracks%",
    "%addtracknum%",
    "%cddbtype%",
    "%cddbid%",
    "%cdnumber%",
    "%totalcds%",
    "%trackcrc%",
    "%tab%",
]


@pytest.fixture
def preferences(tmp_path: Path) -> Preferences:
    return Preferences(tmp_path / "current.cfg")


@pytest.fixture
def dialog(qtbot: QtBot, preferences: Preferences) -> SettingsDialog:
    widget = SettingsDialog("database", settings=preferences)
    qtbot.addWidget(widget)
    return widget


@pytest.fixture
def warnings(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    shown: list[str] = []

    def warning(_parent: QWidget, _title: str, text: str) -> None:
        shown.append(text)

    monkeypatch.setattr(QMessageBox, "warning", warning)
    return shown


def provider_page(dialog: SettingsDialog) -> ProviderPage:
    page = dialog.pages["Metadata Provider"]
    assert isinstance(page, ProviderPage)
    return page


def labels(widget: QWidget) -> list[str]:
    return [label.text() for label in widget.findChildren(QLabel)]


def test_the_sheet_has_eac_pages_in_order(dialog: SettingsDialog) -> None:
    assert dialog.windowTitle() == "Database Options"
    assert [dialog.tabs.tabText(i) for i in range(dialog.tabs.count())] == [
        "Metadata Provider",
        "Proxy",
        "Export",
        "Lyrics",
    ]


def test_provider_page_offers_the_provider_and_its_options_button(
    dialog: SettingsDialog,
) -> None:
    page = provider_page(dialog)
    content = []
    for index in range(page.content.count()):
        item = page.content.itemAt(index)
        assert item is not None
        content.append(item.widget())
    row, button, offline = content[:3]

    assert row is not None and labels(row) == ["Selected metadata provider:"]
    assert row.findChild(QComboBox) is page.sources
    assert button is page.options_button
    assert page.options_button.text() == (
        "Show options of the selected metadata provider"
    )
    assert isinstance(offline, QCheckBox) and offline.text() == "Work offline"

    enabled = {}
    for index in range(page.sources.count()):
        page.sources.setCurrentIndex(index)
        enabled[page.sources.currentData()] = (
            page.options_button.isEnabled(),
            page.offline.isEnabled(),
        )

    assert enabled == {
        "musicbrainz": (True, True),
        "local": (False, False),
        "accuraterip": (False, True),
        "ctdb": (True, True),
        "freedb": (True, True),
        "gd3": (True, True),
    }


@pytest.mark.parametrize(
    ("provider", "title", "texts"),
    [
        (
            "musicbrainz",
            "MusicBrainz Options",
            [
                "Contact email or website:",
                "MusicBrainz requires contact information for online searches.",
            ],
        ),
        (
            "freedb",
            "GNUDB Options",
            [
                "Contact email:",
                "GNUDB requires a contact email for online searches.",
            ],
        ),
        ("ctdb", "CUETools DB Options", ["Search:"]),
        (
            "gd3",
            "GD3 Options",
            [
                "Username:",
                "Password:",
                "Saved with your settings. Leave them empty to sign in when "
                "searching. Lookups may use account credits.",
                "Identify as Exact Audio Copy. Needed for GD3 accounts bought "
                "through EAC.",
            ],
        ),
    ],
)
def test_each_provider_has_its_own_options_dialog(
    dialog: SettingsDialog, provider: str, title: str, texts: list[str]
) -> None:
    page = provider_page(dialog)
    page.sources.setCurrentIndex(page.sources.findData(provider))
    page.options_button.click()
    options = page.options_dialog

    assert isinstance(options, ProviderOptionsDialog)
    assert options.windowTitle() == title
    assert labels(options) == texts
    if provider == "ctdb":
        assert options.ctdb_search is not None
        items = [
            options.ctdb_search.itemText(i) for i in range(options.ctdb_search.count())
        ]
        assert items == ["Normal", "Quick", "Thorough"]
    if provider == "gd3":
        assert options.eac_subscription is not None
        assert options.eac_subscription.text() == "EAC compatibility mode"
        assert not options.eac_subscription.isChecked()
        assert options.gd3_password is not None
        assert options.gd3_password.echoMode() == QLineEdit.EchoMode.Password

    options.reject()


def test_provider_options_are_staged_until_the_sheet_is_saved(
    qtbot: QtBot, preferences: Preferences, dialog: SettingsDialog
) -> None:
    page = provider_page(dialog)
    page.options_button.click()
    options = page.options_dialog
    assert options is not None and options.contact is not None
    options.contact.setText("https://example.org/contact")
    options.accept()

    assert preferences.get("metadata/musicbrainz/contact") == ""

    page.sources.setCurrentIndex(page.sources.findData("ctdb"))
    page.options_button.click()
    search = page.options_dialog
    assert search is not None and search.ctdb_search is not None
    search.ctdb_search.setCurrentIndex(2)
    search.accept()
    dialog.accept()

    saved = Preferences(preferences.path)
    assert saved.get("metadata/musicbrainz/contact") == "https://example.org/contact"
    assert saved.get("metadata/ctdb/search") == "extensive"
    assert saved.get("metadata/provider/name") == "ctdb"

    reopened = SettingsDialog("database", settings=preferences)
    qtbot.addWidget(reopened)
    page = provider_page(reopened)
    page.options_button.click()
    cancelled = page.options_dialog
    assert cancelled is not None and cancelled.ctdb_search is not None
    assert cancelled.ctdb_search.currentData() == "extensive"
    cancelled.ctdb_search.setCurrentIndex(0)
    cancelled.accept()
    reopened.reject()

    assert preferences.get("metadata/ctdb/search") == "extensive"


def test_proxy_fields_follow_their_checkboxes(dialog: SettingsDialog) -> None:
    page = dialog.pages["Proxy"]
    controls = page.controls
    enabled = controls["enabled"]
    authentication = controls["authentication"]
    port = controls["port"]
    password = controls["password"]
    assert isinstance(enabled, QCheckBox) and isinstance(authentication, QCheckBox)
    assert isinstance(port, QSpinBox) and isinstance(password, QLineEdit)

    assert enabled.text() == "Use Proxy Server for HTTP access"
    assert authentication.text() == "Use authentication for Proxy Server"
    assert (port.minimum(), port.maximum()) == (1, 65535)
    assert password.echoMode() == QLineEdit.EchoMode.Password
    assert {text for text in labels(page) if text.endswith(":")} == {
        "Proxy Server:",
        "Port:",
        "Proxy username:",
        "Proxy password:",
    }

    def editable() -> dict[str, bool]:
        return {
            name: controls[name].isEnabled()
            for name in ("host", "port", "authentication", "username", "password")
        }

    assert not any(editable().values())

    enabled.click()
    assert editable() == {
        "host": True,
        "port": True,
        "authentication": True,
        "username": False,
        "password": False,
    }

    authentication.click()
    assert all(editable().values())

    enabled.click()
    assert not any(editable().values())


def test_proxy_settings_round_trip_with_a_plain_text_password(
    preferences: Preferences, dialog: SettingsDialog
) -> None:
    controls = dialog.pages["Proxy"].controls
    values = {
        "host": "proxy.example",
        "username": "user",
        "password": "secret",
    }
    for name, text in values.items():
        control = controls[name]
        assert isinstance(control, QLineEdit)
        control.setText(text)
    port = controls["port"]
    assert isinstance(port, QSpinBox)
    port.setValue(3128)
    for name in ("enabled", "authentication"):
        control = controls[name]
        assert isinstance(control, QCheckBox)
        control.click()
    dialog.accept()

    saved = Preferences(preferences.path)
    assert saved.get("network/proxy/enabled") is True
    assert saved.get("network/proxy/host") == "proxy.example"
    assert saved.get("network/proxy/port") == 3128
    assert saved.get("network/proxy/authentication") is True
    assert saved.get("network/proxy/username") == "user"
    assert saved.get("network/proxy/password") == "secret"
    assert preferences.path is not None
    assert 'password = "secret"' in preferences.path.read_text()


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"enabled": True}, "host name or address"),
        ({"enabled": True, "host": "proxy.example:80"}, "port separately"),
        (
            {"enabled": True, "host": "proxy.example", "authentication": True},
            "username",
        ),
    ],
)
def test_incomplete_proxy_settings_are_not_saved(
    preferences: Preferences,
    dialog: SettingsDialog,
    warnings: list[str],
    changes: dict[str, object],
    message: str,
) -> None:
    controls = dialog.pages["Proxy"].controls
    for name, value in changes.items():
        control = controls[name]
        if isinstance(control, QCheckBox):
            control.setChecked(bool(value))
        elif isinstance(control, QLineEdit):
            control.setText(str(value))
    dialog.accept()

    assert len(warnings) == 1 and message in warnings[0]
    assert "network/proxy/enabled" not in preferences.snapshot.values


def test_export_page_lists_eac_tokens_and_validates_the_line(
    preferences: Preferences, dialog: SettingsDialog, warnings: list[str]
) -> None:
    page = dialog.pages["Export"]
    line = page.controls["export_line"]
    assert isinstance(line, QLineEdit)
    texts = labels(page)

    assert texts[0] == "Construction of database export lines"
    assert line.text() == DEFAULT_EXPORT_LINE
    assert line.maxLength() == 250
    assert [text for text in texts if text.startswith("%")] == EAC_EXPORT_TOKENS
    assert texts[2] == "- Track title"
    assert texts[-1] == "- Tabulator character"

    for invalid in ("%tracknr% %unknown%", "No fields", "100%"):
        line.setText(invalid)
        dialog.accept()
    assert len(warnings) == 3
    assert "%unknown%" in warnings[0]
    assert "needs a field" in warnings[1]
    assert "database/export_line" not in preferences.snapshot.values

    line.setText("%TRACKNR%%tab%%Title% (100%%)")
    dialog.accept()

    assert Preferences(preferences.path).get("database/export_line") == (
        "%TRACKNR%%tab%%Title% (100%%)"
    )


def test_main_window_provider_menu_opens_the_selected_providers_options(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, _transport = window_for(qtbot, tmp_path)
    menu = window.drive.provider_selector.menu()
    assert isinstance(menu, QMenu)
    actions = menu.actions()

    assert actions[-2].isSeparator()
    assert actions[-1] is window.drive.provider_options
    assert actions[-1].text() == "Show options of the selected metadata provider…"
    assert actions[-1].isEnabled()

    actions[-1].trigger()
    options = window.active_dialog
    assert isinstance(options, ProviderOptionsDialog)
    assert options.windowTitle() == "MusicBrainz Options"
    assert options.contact is not None
    assert options.contact.text() == "https://example.org/contact"
    options.contact.setText("someone@example.org")
    options.accept()

    # Outside the sheet, the provider dialog's OK saves at once.
    path = window.controller.settings.path
    assert path is not None
    assert Preferences(path).get("metadata/musicbrainz/contact") == (
        "someone@example.org"
    )

    window.drive.provider_actions["local"].trigger()
    assert not window.drive.provider_options.isEnabled()
    window.drive.provider_actions["gd3"].trigger()
    assert window.drive.provider_options.isEnabled()


def test_database_menu_places_exports_as_eac_does(qtbot: QtBot, tmp_path: Path) -> None:
    window, _transport = window_for(qtbot, tmp_path)
    database = next(menu for menu in window.menus.menus if menu.title() == "&Database")

    def entries(menu: QMenu) -> list[str]:
        return [action.text() for action in menu.actions() if not action.isSeparator()]

    submenus = {
        action.text(): action.menu()
        for action in database.actions()
        if isinstance(action.menu(), QMenu)
    }
    top = entries(database)
    current = submenus["Export CD Information To"]
    whole = submenus["Export Whole Database To"]
    assert isinstance(current, QMenu) and isinstance(whole, QMenu)

    assert top.index("Export Whole Database To") == (
        top.index("Export CD Information To") + 1
    )
    assert top.index("&Browse Database...") == top.index("Export Whole Database To") + 1
    assert entries(current) == [
        "&Clipboard",
        "&Text File...",
        "&DB Text File...",
        "CD&PLAYER.INI",
        "&CSV File...",
        "&.CDT File",
    ]
    assert entries(whole) == ["CD&PLAYER.INI", "&DB Text File..."]
    assert not window.menus.actions["export_library_db_text"].property("unimplemented")
    for name in (
        "export_text",
        "export_db_text",
        "export_csv",
        "export_cdplayer",
        "export_library_cdplayer",
        "import_cdplayer",
        "get_lyrics",
    ):
        assert not window.menus.actions[name].property("unimplemented")
