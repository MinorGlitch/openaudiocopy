"""Metadata sources and their settings, following the original options layout."""

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QLineEdit,
)

from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.widgets.metadata_source import populate_sources

from .page import Binding, SettingsPage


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
    gnudb_email = QLineEdit(str(settings.get("metadata/gnudb/email")))
    gnudb_email.setObjectName("gnudb_email")
    gnudb_row = page.row("Contact email:", gnudb_email)
    gnudb_help = page.label("GNUDB requires a contact email for online searches.")
    search = QComboBox()
    for name, value in (
        ("Normal", "default"),
        ("Quick", "fast"),
        ("Thorough", "extensive"),
    ):
        search.addItem(name, value)
    search.setCurrentIndex(search.findData(settings.get("metadata/ctdb/search")))
    search_row = page.row("Search:", search)
    gd3_help = page.label(
        "Sign in to your GD3 account when searching. Lookups may use account credits."
    )
    eac_subscription = QCheckBox("Use an EAC GD3 subscription")
    eac_subscription.setObjectName("eac_subscription")
    eac_subscription.setChecked(bool(settings.get("metadata/gd3/eac_subscription")))
    page.content.addWidget(eac_subscription)
    offline = QCheckBox("Work offline")
    offline.setChecked(bool(settings.get("metadata/provider/offline")))
    page.content.addWidget(offline)
    page.bindings.extend(
        (
            Binding("metadata/musicbrainz/contact", contact.text),
            Binding("metadata/provider/offline", offline.isChecked),
            Binding("metadata/gnudb/email", gnudb_email.text),
            Binding("metadata/ctdb/search", lambda: str(search.currentData())),
            Binding("metadata/gd3/eac_subscription", eac_subscription.isChecked),
        )
    )

    def refresh() -> None:
        musicbrainz = sources.currentData() == "musicbrainz"
        contact_row.setVisible(musicbrainz)
        contact_help.setVisible(musicbrainz)
        gnudb_row.setVisible(sources.currentData() == "freedb")
        gnudb_help.setVisible(sources.currentData() == "freedb")
        search_row.setVisible(sources.currentData() == "ctdb")
        gd3_help.setVisible(sources.currentData() == "gd3")
        eac_subscription.setVisible(sources.currentData() == "gd3")
        offline.setEnabled(sources.currentData() != "local")

    sources.currentIndexChanged.connect(refresh)
    refresh()
    return page.finish()
