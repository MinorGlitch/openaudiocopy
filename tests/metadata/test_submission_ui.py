"""Submit CD Information in the main window, run in the virtual workspace."""

from pathlib import Path

import pytest
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QMessageBox, QWidget
from pytestqt.qtbot import QtBot

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.demo.services import DemoTransport
from openaudiocopy.external.gnudb.submission import SUBMIT_ENDPOINT
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.metadata_controller import configured_metadata_services
from openaudiocopy.ui.metadata_records import record_from_disc
from openaudiocopy.ui.state import clear_disc_information
from openaudiocopy.ui.workflows import submit_metadata


@pytest.fixture
def window(qtbot: QtBot, tmp_path: Path) -> MainWindow:
    settings = Preferences(tmp_path / "current.cfg")
    settings.update({"metadata/provider/name": "freedb"})
    widget = MainWindow(settings=settings, library_path=tmp_path / "library.sqlite3")
    qtbot.addWidget(widget)
    widget.controller.load_virtual("quick")
    return widget


@pytest.fixture
def answers(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    """Answer Yes to every question and keep the questions and notices."""
    shown: dict[str, list[str]] = {"questions": [], "notices": []}

    def confirmed(_parent: QWidget, text: str, _detail: str) -> bool:
        shown["questions"].append(text)
        return True

    def notice(_parent: QWidget, _icon: QMessageBox.Icon, text: str) -> None:
        shown["notices"].append(text)

    monkeypatch.setattr(submit_metadata, "confirmed", confirmed)
    monkeypatch.setattr(submit_metadata, "_notice", notice)
    return shown


def submissions(window: MainWindow) -> list:
    transport = window.controller.resources.transport
    assert isinstance(transport, DemoTransport)
    return transport.submissions


def apply_gnudb_record(window: MainWindow) -> None:
    controller = window.controller
    drive = controller.audio_drive
    assert drive is not None
    service = configured_metadata_services(controller)["freedb"]
    current = record_from_disc(controller.disc, drive.layout, window.cover.data)
    result = service.lookup(
        drive.layout, current, CancellationToken(), mode=FetchMode.OFFLINE
    )
    controller._apply_library_record(result.candidates[0].record)


def test_submit_is_enabled_only_for_providers_that_take_cd_information(
    window: MainWindow,
) -> None:
    action = window.menus.actions["submit_metadata"]
    assert action.text() == "&Submit CD Information To Metadata Provider"

    for provider, enabled in (
        ("freedb", True),
        ("musicbrainz", True),
        ("accuraterip", False),
        ("ctdb", False),
        ("gd3", False),
        ("local", False),
    ):
        window.controller.select_metadata_provider(provider)
        assert action.isEnabled() is enabled, provider
        assert window.drive.buttons["submit"].isEnabled() is enabled, provider

    window.controller.clear_disc()
    window.controller.select_metadata_provider("freedb")
    assert not action.isEnabled()
    assert not window.drive.buttons["submit"].isEnabled()


def test_information_nobody_entered_is_refused_before_asking(
    window: MainWindow, answers: dict[str, list[str]]
) -> None:
    clear_disc_information(window.controller.disc, "Track")

    window.menus.actions["submit_metadata"].trigger()

    assert answers["questions"] == []
    assert answers["notices"] == [
        "CD information incompatible with GNUDB\n\nIncorrect CD artist name"
    ]
    assert submissions(window) == []


def test_an_edited_gnudb_record_is_sent_as_its_next_revision(
    window: MainWindow, answers: dict[str, list[str]], qtbot: QtBot
) -> None:
    apply_gnudb_record(window)
    window.controller.disc.tracks[0].title = "Opening (2026 edit)"

    window.menus.actions["submit_metadata"].trigger()

    assert answers["questions"] == [
        "Are you really sure to submit this CD to the selected metadata "
        "provider, GNUDB?"
    ]
    qtbot.waitUntil(lambda: len(submissions(window)) == 1)
    [request] = submissions(window)
    assert request.url == SUBMIT_ENDPOINT
    assert dict(request.headers)["Category"] == "data"
    assert dict(request.headers)["User-Email"] == "virtual@workspace.invalid"
    body = request.body.decode("utf-8")
    assert "# Revision: 1\n" in body
    assert "TTITLE0=Opening (2026 edit)\n" in body

    dialog = next(
        widget
        for widget in window.findChildren(submit_metadata.SubmissionDialog)
        if widget.isVisible()
    )
    qtbot.waitUntil(lambda: dialog.receipt is not None)
    assert "OK, submission has been sent." in dialog.status.text()


def test_an_unchanged_gnudb_record_is_not_sent(
    window: MainWindow, answers: dict[str, list[str]], qtbot: QtBot
) -> None:
    apply_gnudb_record(window)

    window.menus.actions["submit_metadata"].trigger()

    dialog = next(
        widget
        for widget in window.findChildren(submit_metadata.SubmissionDialog)
        if widget.isVisible()
    )
    qtbot.waitUntil(lambda: not dialog.busy)
    assert "already has this CD information" in dialog.status.text()
    assert submissions(window) == []


def test_the_virtual_workspace_shows_the_musicbrainz_link_without_opening_it(
    window: MainWindow,
    answers: dict[str, list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opened: list[object] = []
    monkeypatch.setattr(QDesktopServices, "openUrl", opened.append)
    window.controller.select_metadata_provider("musicbrainz")

    window.drive.buttons["submit"].click()

    assert opened == []
    [notice] = answers["notices"]
    assert "does not open MusicBrainz" in notice
    assert "https://musicbrainz.org/cdtoc/attach?id=" in notice


def test_a_real_disc_opens_the_musicbrainz_page_after_asking(
    window: MainWindow,
    answers: dict[str, list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opened: list[str] = []
    monkeypatch.setattr(
        QDesktopServices, "openUrl", lambda url: opened.append(url.toString()) or True
    )
    window.controller.select_metadata_provider("musicbrainz")
    # Treat the loaded disc as a real one; nothing is opened outside the test.
    window.controller.virtual_workspace = None

    window.menus.actions["submit_metadata"].trigger()

    assert answers["questions"] == [
        "Open MusicBrainz to attach this CD's disc ID to a release?"
    ]
    [url] = opened
    assert url.startswith("https://musicbrainz.org/cdtoc/attach?id=")
