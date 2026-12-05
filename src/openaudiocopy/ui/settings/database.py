"""Database Options: EAC's freedb / Database Options sheet (F12).

Metadata Provider, Proxy and Export follow EAC 1.8's pages. Work offline is
OAC's addition to the provider page. Lyrics holds EAC's "Lyrics search server",
a page EAC 1.8 has but never opens; OAC searches LRCLIB at that address.
"""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QWidget,
)

from openaudiocopy.library.export_lines import (
    EXPORT_LINE_TOKENS,
    MAX_EXPORT_LINE_LENGTH,
)
from openaudiocopy.preferences import Preferences
from openaudiocopy.preferences.fields import SettingValue
from openaudiocopy.ui.widgets.metadata_source import populate_sources

from .page import Binding, SettingsPage, enabled_by
from .provider_options import PROVIDER_OPTIONS, ProviderOptionsDialog, has_options


class ProviderPage(SettingsPage):
    """The provider choice. Each provider's own options open in a small dialog,
    whose edits stay staged here until Database Options is saved."""

    def __init__(self, settings: Preferences) -> None:
        super().__init__(settings, "metadata/provider")

        self.options_dialog: ProviderOptionsDialog | None = None
        self.staged_options: dict[str, SettingValue] = {
            key: settings.get(key) for keys in PROVIDER_OPTIONS.values() for key in keys
        }

        self.sources = QComboBox()
        populate_sources(self.sources, str(settings.get("metadata/provider/name")))
        self._register("name", self.sources, lambda: str(self.sources.currentData()))

        self.options_button = QPushButton(
            "Show options of the selected metadata provider"
        )
        self.options_button.setObjectName("provider_options")

        self.row("Selected metadata provider:", self.sources)
        self.content.addWidget(self.options_button)
        self.offline = self.check("offline", "Work offline")
        self.bindings.extend(
            Binding(key, lambda key=key: self.staged_options[key])
            for key in self.staged_options
        )

        self.sources.currentIndexChanged.connect(self._refresh)
        self.options_button.clicked.connect(self.show_options)

        self._refresh()
        self.finish()

    def _refresh(self) -> None:
        selected = str(self.sources.currentData())
        self.options_button.setEnabled(has_options(selected))
        self.offline.setEnabled(selected != "local")

    def show_options(self) -> None:
        dialog = ProviderOptionsDialog(
            str(self.sources.currentData()),
            self.staged_options,
            self,
        )
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.accepted.connect(lambda: self.staged_options.update(dialog.values()))
        dialog.finished.connect(self._options_closed)
        self.options_dialog = dialog
        dialog.open()

    def _options_closed(self) -> None:
        self.options_dialog = None


def provider(settings: Preferences) -> SettingsPage:
    return ProviderPage(settings)


def proxy(settings: Preferences) -> SettingsPage:
    page = SettingsPage(settings, "network/proxy")

    enabled = page.check("enabled", "Use Proxy Server for HTTP access")
    host = page.field("host")
    port = page.number("port", 8080, 1, 65535)
    server_row = page.row("Proxy Server:", host, "Port:", port)

    authentication = page.check("authentication", "Use authentication for Proxy Server")
    username = page.field("username")
    password = page.field("password")
    password.setEchoMode(QLineEdit.EchoMode.Password)
    credentials_row = page.row("Proxy username:", username, "Proxy password:", password)
    page.label(
        "OAC saves the proxy password as plain text in its settings file. "
        "Leave it empty to be asked for it once per session instead."
    )

    def refresh_credentials() -> None:
        credentials_row.setEnabled(enabled.isChecked() and authentication.isChecked())

    enabled_by(enabled, server_row, authentication)
    enabled.toggled.connect(refresh_credentials)
    authentication.toggled.connect(refresh_credentials)

    refresh_credentials()
    return page.finish()


def lyrics(settings: Preferences) -> SettingsPage:
    page = SettingsPage(settings, "metadata/lyrics")

    server = page.field("server")
    server.setMaxLength(256)
    page.row("Lyrics search server :", server)
    page.label(
        "Get Lyrics From Metadata Provider (Database menu) searches an LRCLIB "
        "server, such as https://lrclib.net."
    )
    return page.finish()


def export(settings: Preferences) -> SettingsPage:
    page = SettingsPage(settings, "database")

    page.label("Construction of database export lines")
    line = page.field("export_line")
    line.setMaxLength(MAX_EXPORT_LINE_LENGTH)
    page.content.addWidget(line)

    tokens = QWidget()
    grid = QFormLayout(tokens)
    grid.setFormAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
    grid.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
    grid.setContentsMargins(0, 4, 0, 4)
    grid.setVerticalSpacing(1)

    for token, description in EXPORT_LINE_TOKENS:
        grid.addRow(token, QLabel("- " + description))

    page.content.addWidget(tokens)
    return page.finish()
