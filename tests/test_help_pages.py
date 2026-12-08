"""Help (F1) opens the website's page for the window in use."""

from pathlib import Path

import pytest
from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices, QKeySequence
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from openaudiocopy.core.shortcuts import BY_KEY, Scope, default_keys
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.help_pages import SITE, WINDOW_PAGES, heading_anchor, help_path
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.settings import SettingsDialog
from openaudiocopy.ui.shortcuts import shortcut_bindings


def test_anchors_match_the_websites_headings() -> None:
    assert heading_anchor("Offset / Speed") == "offset--speed"
    assert heading_anchor("Extraction Method") == "extraction-method"
    assert heading_anchor("Character Replacements") == "character-replacements"
    assert heading_anchor("ID3 Tag") == "id3-tag"


def test_an_options_sheet_opens_at_its_current_tab(
    qtbot: QtBot, tmp_path: Path
) -> None:
    dialog = SettingsDialog("drive", settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(dialog)
    dialog.show_page("Offset / Speed")
    assert help_path(dialog) == "/reference/drive-options/#offset--speed"

    oac = SettingsDialog("eac", settings=Preferences(tmp_path / "other.cfg"))
    qtbot.addWidget(oac)
    assert help_path(oac).startswith("/reference/oac-options/#")


def test_f1_opens_the_page_of_the_window_in_use(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[str] = []

    def open_url(url: QUrl) -> bool:
        opened.append(url.toString())
        return True

    monkeypatch.setattr(QDesktopServices, "openUrl", open_url)
    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)
    window.show()
    window.activateWindow()
    qtbot.waitUntil(lambda: QApplication.activeWindow() is window)

    window.menus.actions["help"].trigger()
    assert opened == [f"{SITE}/reference/main-window/"]

    # In a dialog, which the main window's menu shortcut does not reach.
    dialog = SettingsDialog(
        "compression", settings=Preferences(tmp_path / "other.cfg"), parent=window
    )
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.activateWindow()
    qtbot.waitUntil(lambda: QApplication.activeWindow() is dialog)
    # F1, or ⌘? on macOS.
    (help_key,) = default_keys(BY_KEY[Scope.MAIN, "help"], shortcut_bindings().platform)
    QTest.keySequence(dialog, QKeySequence(help_key))
    assert opened[-1] == f"{SITE}/reference/compression-options/#output-presets"


def test_detection_and_cd_information_windows_open_their_own_pages() -> None:
    # Windows that once shared a title; each now has its own and its own page.
    detection = (
        "DriveFeaturesDialog",
        "OffsetDetectionDialog",
        "LayoutDiscoveryDialog",
        "OffsetMeasurementDialog",
    )
    cd_information = (
        "CDInformationDialog",
        "DiscInformationDialog",
        "CdrInformationDialog",
    )
    for windows in (detection, cd_information):
        pages = [WINDOW_PAGES[name] for name in windows]
        assert len(set(pages)) == len(pages)
