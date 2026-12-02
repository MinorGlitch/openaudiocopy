"""Provider selection, useful errors and one Apply action for the loaded CD."""

from dataclasses import replace
from pathlib import Path

from PySide6.QtWidgets import QCheckBox, QComboBox, QLineEdit, QToolButton
from pytestqt.qtbot import QtBot
from support.http import ScriptedTransport
from support.metadata_ui import window_for
from support.musicbrainz import MusicBrainzService

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.external.http import Request, Response
from openaudiocopy.library.repository import Library
from openaudiocopy.ui.icons import icon
from openaudiocopy.ui.metadata_records import record_from_disc
from openaudiocopy.ui.settings import SettingsDialog
from openaudiocopy.ui.settings.database import ProviderPage
from openaudiocopy.ui.workflows.metadata import MetadataDialog


def test_toolbar_opens_the_selected_provider_and_searches_automatically(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, transport = window_for(qtbot, tmp_path)
    button = window.drive.buttons["metadata"]
    selector = window.drive.provider_selector
    assert selector.popupMode() == QToolButton.ToolButtonPopupMode.InstantPopup
    assert selector.menu() is not None
    assert button.menu() is None
    assert window.drive.provider_actions["ctdb"].isEnabled()
    window.drive.provider_actions["local"].trigger()
    assert window.controller.settings.get("metadata/provider/name") == "local"
    assert (
        button.icon().pixmap(28, 28).toImage()
        == icon("provider-local").pixmap(28, 28).toImage()
    )
    button.click()
    dialog = window.active_dialog
    assert isinstance(dialog, MetadataDialog)
    qtbot.waitUntil(lambda: not dialog.busy)
    assert dialog.source_id == "local"
    assert not dialog.candidates and not transport.requests
    assert not hasattr(dialog, "search") and not hasattr(dialog, "source")
    assert dialog.retry.isHidden()
    assert "No matching" in dialog.status.text()
    assert not hasattr(dialog, "save_library")

    dialog.reject()
    window.drive.provider_actions["musicbrainz"].trigger()
    assert window.controller.settings.get("metadata/provider/name") == "musicbrainz"
    assert window.drive.provider_actions["musicbrainz"].isChecked()
    assert (
        button.icon().pixmap(28, 28).toImage()
        == icon("provider-musicbrainz").pixmap(28, 28).toImage()
    )
    button.click()
    dialog = window.active_dialog
    assert isinstance(dialog, MetadataDialog)
    qtbot.waitUntil(lambda: not dialog.busy)
    assert dialog.source_id == "musicbrainz"
    assert dialog.candidates and len(transport.requests) == 1
    assert "cache" not in dialog.status.text().lower()
    dialog.review.select_all()
    dialog.apply()
    qtbot.waitUntil(lambda: window.active_dialog is None)
    library = Library(tmp_path / "library.sqlite3")
    assert library.count() == 1
    saved = library.get(library.list_discs()[0][0])
    assert saved.metadata.title == window.controller.disc.title == "Lookup album"


class UnavailableTransport(ScriptedTransport[MusicBrainzService]):
    available = False

    def send(self, request: Request, cancel: CancellationToken) -> Response:
        cancel.check()
        if self.available:
            return super().send(request, cancel)
        return Response(503, b"")


def test_service_errors_explain_the_next_action_without_http_details(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, _transport = window_for(qtbot, tmp_path)
    drive = window.controller.audio_drive
    assert drive is not None
    window.controller.resources = UnavailableTransport(
        MusicBrainzService(drive.layout)
    ).client(tmp_path)
    window.controller.execute("get_metadata")
    dialog = window.active_dialog
    assert isinstance(dialog, MetadataDialog)
    qtbot.waitUntil(lambda: not dialog.busy)
    assert dialog.status.text() == (
        "MusicBrainz is unavailable right now. Please try again later."
    )
    assert not dialog.candidates
    assert not dialog.retry.isHidden()
    dialog.reject()
    assert Library(tmp_path / "library.sqlite3").count() == 0


def test_failed_automatic_lookup_can_retry_without_reopening(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, _transport = window_for(qtbot, tmp_path)
    drive = window.controller.audio_drive
    assert drive is not None
    transport = UnavailableTransport(MusicBrainzService(drive.layout))
    window.controller.resources = transport.client(tmp_path)
    window.drive.buttons["metadata"].click()
    dialog = window.active_dialog
    assert isinstance(dialog, MetadataDialog)
    qtbot.waitUntil(lambda: not dialog.busy)
    assert not dialog.candidates and not dialog.retry.isHidden()
    transport.available = True
    dialog.retry.click()
    qtbot.waitUntil(lambda: not dialog.busy)
    assert dialog.candidates and dialog.retry.isHidden()
    assert len(transport.requests) == 1
    assert Library(tmp_path / "library.sqlite3").count() == 0


def test_selected_online_provider_is_not_replaced_by_a_local_result(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, transport = window_for(qtbot, tmp_path)
    controller = window.controller
    drive = controller.audio_drive
    assert drive is not None
    current = record_from_disc(controller.disc, drive.layout, b"")
    stored = replace(current, metadata=replace(current.metadata, title="Local edition"))
    library = Library(tmp_path / "library.sqlite3")
    library.save_metadata(stored, CancellationToken())

    window.drive.buttons["metadata"].click()
    dialog = window.active_dialog
    assert isinstance(dialog, MetadataDialog)
    qtbot.waitUntil(lambda: not dialog.busy)
    assert len(transport.requests) == 1
    assert dialog.candidates[0].source == "MusicBrainz"
    assert dialog.candidates[0].record.metadata.title == "Lookup album"
    dialog.reject()
    assert library.get(stored.identifier).metadata.title == "Local edition"

    controller.settings.update({"metadata/provider/offline": True})
    window.drive.buttons["metadata"].click()
    dialog = window.active_dialog
    assert isinstance(dialog, MetadataDialog)
    qtbot.waitUntil(lambda: not dialog.busy)
    assert dialog.candidates[0].source == "MusicBrainz"
    assert len(transport.requests) == 1


def test_provider_settings_update_toolbar_on_accept_only(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, _transport = window_for(qtbot, tmp_path)
    window.controller.execute("settings_database")
    dialog = window.active_dialog
    assert isinstance(dialog, SettingsDialog)
    sources = dialog.pages["Metadata Provider"].controls["name"]
    assert isinstance(sources, QComboBox)
    sources.setCurrentIndex(sources.findData("local"))
    assert window.drive.provider_actions["musicbrainz"].isChecked()
    dialog.accept()
    assert window.drive.provider_actions["local"].isChecked()
    assert window.controller.settings.get("metadata/provider/name") == "local"


def test_gd3_options_save_the_account_and_compatibility_mode_for_lookups(
    qtbot: QtBot, tmp_path: Path
) -> None:
    from support.gd3 import ACCOUNT, Gd3Service, client
    from support.http import ScriptedTransport

    from openaudiocopy.preferences import Preferences

    window, _transport = window_for(qtbot, tmp_path)
    controller = window.controller
    assert controller.settings.get("metadata/gd3/eac_subscription") is False
    controller.execute("settings_database")
    settings = window.active_dialog
    assert isinstance(settings, SettingsDialog)
    page = settings.pages["Metadata Provider"]
    assert isinstance(page, ProviderPage)
    page.sources.setCurrentIndex(page.sources.findData("gd3"))
    page.options_button.click()
    options = page.options_dialog
    assert options is not None and options.windowTitle() == "GD3 Options"
    username = options.findChild(QLineEdit, "gd3_username")
    password = options.findChild(QLineEdit, "gd3_password")
    option = options.findChild(QCheckBox, "eac_subscription")
    assert username is not None and password is not None
    assert option is not None and not option.isChecked()
    username.setText(f" {ACCOUNT.username} ")
    password.setText(ACCOUNT.password)
    option.setChecked(True)
    options.accept()
    # The provider dialog's OK stages the change; the sheet's OK saves it.
    assert controller.settings.get("metadata/gd3/eac_subscription") is False
    assert controller.settings.get("metadata/gd3/username") == ""
    settings.accept()
    saved = Preferences(controller.settings.path)
    assert saved.get("metadata/gd3/eac_subscription") is True
    assert saved.get("metadata/gd3/username") == ACCOUNT.username
    assert saved.get("metadata/gd3/password") == ACCOUNT.password

    # A saved account searches straight away, with no sign-in window.
    transport = ScriptedTransport(Gd3Service())
    controller.resources = client(transport, tmp_path)
    controller.execute("get_metadata")
    dialog = window.active_dialog
    assert isinstance(dialog, MetadataDialog)
    qtbot.waitUntil(lambda: not dialog.busy)
    assert dialog.candidates
    assert len(transport.requests) == 1
    body = transport.requests[0].body
    assert f"<ns1:Username>{ACCOUNT.username}</ns1:Username>".encode() in body
    assert b"EACCDRipper" in body
    assert transport.requests[0].user_agent.startswith(
        "Mozilla/4.0 (compatible; MSIE 6.0; MS Web Services Client Protocol "
    )
    assert controller.gd3_credentials is None
