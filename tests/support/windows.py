"""Main windows prepared for extraction and selection tests."""

from collections.abc import Iterator
from pathlib import Path
from threading import Event

import pytest
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QDialog, QTableWidget, QTableWidgetItem
from pytestqt.qtbot import QtBot
from shiboken6 import isValid

from openaudiocopy.core.models.units import SampleFrameCount, SampleFramePosition
from openaudiocopy.devices.hardware.interfaces import HardwareBackend
from openaudiocopy.devices.hardware.service import HardwareService
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.controller import WindowController
from openaudiocopy.ui.main_window import MainWindow
from support.indexed_disc import PCM, indexed_drive
from support.outputs import image_drive


def use_backend(controller: WindowController, backend: HardwareBackend) -> None:
    """Let the window check the scripted drive a test loads, as it would a real one.

    Against the tests' default computer without drives, a drive check finds
    the loaded drive gone and clears it.
    """
    controller.hardware = HardwareService(backend)


@pytest.fixture
def extraction_window(qtbot: QtBot, tmp_path: Path) -> Iterator[MainWindow]:
    settings = Preferences(tmp_path / "current.cfg")
    settings.update(
        {
            "drive/offset/accuraterip": False,
            "general/show_status": True,
        }
    )
    window = MainWindow(settings=settings, library_path=tmp_path / "library.sqlite3")
    window.controller.load_drive(image_drive())
    window.show()

    # These tests deliberately destroy the window before normal QtBot teardown.
    try:
        yield window
    finally:
        if isValid(window):
            window.close()
            qtbot.waitUntil(lambda: not window.isVisible(), timeout=10000)
            window.deleteLater()
            QCoreApplication.sendPostedEvents(window, QEvent.Type.DeferredDelete)


def library_window(qtbot: QtBot, tmp_path: Path) -> MainWindow:
    window = MainWindow(
        settings=Preferences(tmp_path / "current.cfg"),
        library_path=tmp_path / "library.sqlite3",
    )
    qtbot.addWidget(window)
    return window


def make_window(qtbot: QtBot, tmp_path: Path) -> MainWindow:
    settings = Preferences(tmp_path / "current.cfg")
    settings.update({"drive/extraction/mode": "burst", "general/show_status": False})
    window = MainWindow(settings=settings)
    qtbot.addWidget(window)
    window.controller.load_drive(indexed_drive())
    window.show()
    return window


class BlockingAudio:
    def __init__(self) -> None:
        self.entered = Event()
        self.released = Event()

    def read(self, start: SampleFramePosition, count: SampleFrameCount) -> bytes:
        self.entered.set()
        assert self.released.wait(5)
        return PCM[start * 4 : (start + count) * 4]


def record_finished(dialog: QDialog) -> list[int]:
    """Collect the results a dialog finishes with, from its public signal."""
    results: list[int] = []
    dialog.finished.connect(results.append)
    return results


def table_item(table: QTableWidget, row: int, column: int) -> QTableWidgetItem:
    """Return a table cell through the public Qt API, failing if it is empty."""
    item = table.item(row, column)
    assert item is not None
    return item
