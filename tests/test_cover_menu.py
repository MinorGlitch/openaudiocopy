"""The cover image's menu in the virtual workspace."""

from pathlib import Path

import pytest
from PySide6.QtWidgets import QFileDialog, QMessageBox
from pytestqt.qtbot import QtBot

from openaudiocopy.external.http import HttpxTransport
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.workflows.cover_image import CoverSearchDialog


@pytest.fixture
def window(qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> MainWindow:
    def network_forbidden(*_args: object, **_kwargs: object) -> None:
        pytest.fail("The virtual workspace attempted a real HTTP request")

    monkeypatch.setattr(HttpxTransport, "send", network_forbidden)
    widget = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(widget)
    widget.show()
    widget.controller.load_virtual("quick")
    return widget


def entries(window: MainWindow) -> dict[str, bool]:
    menu = window.cover.cover_menu()
    return {a.text(): a.isEnabled() for a in menu.actions() if not a.isSeparator()}


def search(window: MainWindow, qtbot: QtBot) -> CoverSearchDialog:
    window.cover.search_requested.emit()
    dialog = window.active_dialog
    assert isinstance(dialog, CoverSearchDialog)
    qtbot.waitUntil(lambda: dialog.use_button.isEnabled(), timeout=10000)
    return dialog


def test_the_menu_has_eac_s_entries_beside_load_cover(window: MainWindow) -> None:
    window.cover.clear_cover()

    assert entries(window) == {
        "Load cover from file...": True,
        "&Remove Cover Image": False,
        "&Save Cover Image To File": False,
        "Get &New Image From Metadata Provider": True,
    }


def test_a_new_image_replaces_the_cover_and_cancel_keeps_it(
    window: MainWindow, qtbot: QtBot
) -> None:
    window.cover.clear_cover()
    dialog = search(window, qtbot)
    assert dialog.list.count() >= 2
    assert "Front" in dialog.list.item(0).text()

    artwork = dialog.artwork
    assert artwork is not None
    with qtbot.waitSignal(dialog.finished):
        dialog.use_button.click()
    chosen = window.cover.data
    assert chosen == artwork.data

    # Cancelling another search leaves that cover in place.
    again = search(window, qtbot)
    with qtbot.waitSignal(again.finished):
        again.reject()
    assert window.cover.data == chosen


def test_save_writes_the_cover_s_own_bytes(
    window: MainWindow, qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dialog = search(window, qtbot)
    with qtbot.waitSignal(dialog.finished):
        dialog.use_button.click()
    proposed: list[str] = []

    def save_as(
        _parent: object, _title: str, name: str, _filter: str
    ) -> tuple[str, str]:
        proposed.append(name)
        return str(tmp_path / "saved.png"), ""

    monkeypatch.setattr(QFileDialog, "getSaveFileName", save_as)
    window.cover.save_requested.emit()

    assert Path(proposed[0]).name == "folder.png"
    assert (tmp_path / "saved.png").read_bytes() == window.cover.data


def test_a_disc_without_a_musicbrainz_release_explains_the_way(
    window: MainWindow,
) -> None:
    window.controller.disc.identifiers = ()
    window.cover.search_requested.emit()
    message = window.active_dialog
    assert isinstance(message, QMessageBox)
    assert "MusicBrainz first" in message.text()
    message.reject()
