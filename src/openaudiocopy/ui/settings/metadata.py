"""Metadata sources and their settings, following the original options layout."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QWidget,
)

from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.widgets.metadata_source import populate_sources

from .page import Binding, SettingsPage, enabled_by, indented


def provider(settings: Preferences) -> SettingsPage:
    page = SettingsPage(settings, "metadata/provider")
    page.label("Choose where to look up album and track information.")
    sources = QComboBox()
    populate_sources(sources, str(settings.get("metadata/provider/name")))
    page._register("name", sources, lambda: str(sources.currentData()))
    page.row("Metadata provider:", sources)

    contact = QLineEdit(str(settings.get("metadata/musicbrainz/contact")))
    contact.setObjectName("contact")
    contact_row = page.row("Contact email or website:", contact)
    contact_help = page.label(
        "MusicBrainz requires contact information for online searches."
    )
    offline = QCheckBox("Work offline")
    offline.setChecked(bool(settings.get("metadata/musicbrainz/offline")))
    page.content.addWidget(offline)
    page.bindings.extend(
        (
            Binding("metadata/musicbrainz/contact", contact.text),
            Binding("metadata/musicbrainz/offline", offline.isChecked),
        )
    )

    def refresh() -> None:
        musicbrainz = sources.currentData() == "musicbrainz"
        contact_row.setVisible(musicbrainz)
        contact_help.setVisible(musicbrainz)
        offline.setEnabled(musicbrainz)

    sources.currentIndexChanged.connect(refresh)
    refresh()
    return page.finish()


def online(settings: Preferences) -> SettingsPage:
    page = SettingsPage(settings, "metadata/online")
    page.row("Your e-mail address:", page.field("email"))
    page.content.addSpacing(20)

    proxy = page.check("proxy", "Use Proxy Server for HTTP access")
    server = page.field("proxy_server")
    port = page.number("proxy_port", 8080, 1, 65535)
    page.row("Proxy Server:", server, "Port:", port, indent=24)
    auth = page.check("proxy_auth", "Use authentication for Proxy Server")
    indented(page, auth)
    username = page.field("proxy_username")

    password = QLineEdit()
    password.setObjectName("proxy_password")
    password.setEchoMode(QLineEdit.EchoMode.Password)
    password.setToolTip("Passwords are not saved by the UI preview.")
    page.form(("Proxy username:", username), ("Proxy password:", password), indent=48)
    enabled_by(proxy, server, port, auth)

    def refresh_auth() -> None:
        enabled = proxy.isChecked() and auth.isChecked()
        username.setEnabled(enabled)
        password.setEnabled(enabled)

    proxy.toggled.connect(refresh_auth)
    auth.toggled.connect(refresh_auth)
    refresh_auth()

    return page.finish()


def local(settings: Preferences) -> SettingsPage:
    page = SettingsPage(settings, "metadata/local")
    enabled = page.check("enabled", "Use local freedb database")

    path = page.directory("path")
    browse = page.browse(path, directory=True)
    page.row("Local freedb path:", path, browse)

    group, selected = page.radio_group("format", 1)
    windows = page.radio(
        group, "windows_format", "Windows freedb file format", 0, selected
    )
    unix = page.radio(group, "unix_format", "Unix freedb file format", 1, selected)
    page.label(
        "The Windows freedb file format is better for FAT16 "
        "and other older filesystems; "
        "the Unix file format creates a file for each freedb entry."
    )
    enabled_by(enabled, path, browse, windows, unix)

    page.indent_after(enabled)
    return page.finish()


EXPORT_FIELDS = (
    ("%title%", "Track title"),
    ("%artist%", "Track artist"),
    ("%year%", "Release year"),
    ("%tracknr%", "Track number"),
    ("%albumtitle%", "CD title"),
    ("%genre%", "ID3 music type"),
    ("%cddbtype%", "freedb music type"),
    ("%albumartist%", "CD artist"),
    ("%tracklen%", "Track length"),
    ("%tab%", "Tabulator character"),
    ("%cddbid%", "freedb ID"),
    ("%comment%", "CD comment"),
    ("%cdnumber%", "Number of the CD within a set"),
    ("%totalcds%", "Number of CDs in a set"),
    ("%composer%", "Track composer"),
    ("%albumcomposer%", "CD composer"),
    ("%trackcrc%", "CRC value for the track"),
    ("%numtracks%", "Total number of tracks on the CD"),
    ("%addtracknum%", "Track number (continued from last CD)"),
    ("%albuminterpret%", "CD interpret"),
)


def export(settings: Preferences) -> SettingsPage:
    page = SettingsPage(settings, "metadata/export")
    page.label("Construction of database export lines")
    page.content.addWidget(
        page.field("scheme", "%albumartist%%tab%%albumtitle%%tab%%tracknr%%tab%%title%")
    )

    fields = QWidget()
    layout = QFormLayout(fields)
    layout.setFormAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
    layout.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
    layout.setContentsMargins(0, 12, 0, 0)
    layout.setVerticalSpacing(2)

    for token, description in EXPORT_FIELDS:
        layout.addRow(token, QLabel("- " + description))

    page.content.addWidget(fields)
    return page.finish()
