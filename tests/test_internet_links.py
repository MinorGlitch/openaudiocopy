"""Help → Internet Links opens the services and encoders OAC uses."""

from pathlib import Path

import pytest
from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QMenu
from pytestqt.qtbot import QtBot

from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.internet_links import INTERNET_LINKS
from openaudiocopy.ui.main_window import MainWindow


def test_each_link_opens_its_page(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[str] = []

    def open_url(url: QUrl) -> bool:
        opened.append(url.toString())
        return True

    monkeypatch.setattr(QDesktopServices, "openUrl", open_url)
    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)

    help_menu = next(
        menu
        for action in window.menuBar().actions()
        if action.text() == "&Help" and isinstance(menu := action.menu(), QMenu)
    )
    links = next(
        menu
        for action in help_menu.actions()
        if action.text() == "&Internet Links"
        and isinstance(menu := action.menu(), QMenu)
    )
    assert [action.text() for action in links.actions()] == [
        link.text for link in INTERNET_LINKS
    ]
    for link in INTERNET_LINKS:
        window.menus.actions[link.command].trigger()
    assert opened == [link.url for link in INTERNET_LINKS]
    assert all(url.startswith("https://") for url in opened)
