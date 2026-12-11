"""Beginner mode's menus in every open window, following the saved preference."""

from collections.abc import Callable

import shiboken6
from PySide6.QtCore import QObject
from PySide6.QtWidgets import QApplication, QWidget

from openaudiocopy.core.shortcuts.assignments import SettingReader
from openaudiocopy.preferences.beginner import BEGINNER_MODE

type ShowMenus = Callable[[bool], None]


class BeginnerMenus(QObject):
    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)

        self.beginner = False
        self._windows: list[tuple[QWidget, ShowMenus]] = []

    def bind(self, window: QWidget, show: ShowMenus) -> None:
        """Show a window's menus for the mode, now and whenever it changes."""
        self._windows.append((window, show))
        show(self.beginner)

    def refresh(self, read: SettingReader) -> None:
        self.beginner = bool(read(BEGINNER_MODE))
        self._windows = [
            entry for entry in self._windows if shiboken6.isValid(entry[0])
        ]
        for _window, show in self._windows:
            show(self.beginner)


def beginner_menus() -> BeginnerMenus:
    """Return the application's beginner-mode menus, created on first use."""
    app = QApplication.instance()
    if not isinstance(app, QApplication):
        raise RuntimeError("Beginner mode needs a running QApplication")

    menus = app.findChild(BeginnerMenus, "beginner_menus")
    if menus is None:
        menus = BeginnerMenus(app)
        menus.setObjectName("beginner_menus")
    return menus
