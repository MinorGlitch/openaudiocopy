"""Put the shortcuts in effect on each window's actions.

Windows register their actions by command name. Saved changes reach every
open window at once.

Exact Audio Copy's keys come before its menu letters: Alt+T opens Extended
Track Information, not the Tools menu, and the menu is still reached with
Alt and then T. Qt treats a key that is both a shortcut and a menu letter as
ambiguous and runs neither, so the clash is settled here for the command.
"""

from collections.abc import Mapping

import shiboken6
from PySide6.QtCore import QEvent, QObject
from PySide6.QtGui import QAction, QKeySequence, QShortcutEvent
from PySide6.QtWidgets import QApplication, QWidget

from openaudiocopy.core.shortcuts import (
    BY_KEY,
    Platform,
    Scope,
    assignments,
    current_platform,
    default_keys,
)
from openaudiocopy.core.shortcuts.assignments import SettingReader


class ShortcutBindings(QObject):
    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.platform: Platform = current_platform()
        self._read: SettingReader | None = None
        self._windows: list[tuple[Scope, QWidget, dict[str, QAction]]] = []

    def bind(
        self, scope: Scope, window: QWidget, actions: Mapping[str, QAction]
    ) -> None:
        unknown = [name for name in actions if (scope, name) not in BY_KEY]
        if unknown:
            raise ValueError(f"No {scope} shortcut commands: {', '.join(unknown)}")

        self._windows.append((scope, window, dict(actions)))
        self._apply(scope, dict(actions))

    def refresh(self, read: SettingReader | None) -> None:
        self._read = read
        self._windows = [entry for entry in self._windows if _alive(entry[1])]
        for scope, _window, actions in self._windows:
            self._apply(scope, actions)

    def keys(self, scope: Scope, name: str) -> tuple[str, ...]:
        command = BY_KEY[scope, name]
        if self._read is None:
            return default_keys(command, self.platform)
        return assignments(self._read, self.platform)[command]

    def _apply(self, scope: Scope, actions: dict[str, QAction]) -> None:
        assigned = (
            assignments(self._read, self.platform) if self._read is not None else None
        )
        for name, action in actions.items():
            if not shiboken6.isValid(action):
                continue
            command = BY_KEY[scope, name]
            keys = (
                assigned[command]
                if assigned is not None
                else default_keys(command, self.platform)
            )
            action.setShortcuts([QKeySequence(key) for key in keys])

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        ambiguous = (
            event.type() == QEvent.Type.Shortcut
            and isinstance(event, QShortcutEvent)
            and event.isAmbiguous()
        )
        if ambiguous:
            assert isinstance(event, QShortcutEvent)
            action = self._command_for(event.key())
            if action is not None:
                action.trigger()
                return True
        return super().eventFilter(watched, event)

    def _command_for(self, key: QKeySequence) -> QAction | None:
        """Return the enabled command of the active window that owns a key."""
        for _scope, window, actions in self._windows:
            if not _alive(window) or not window.isActiveWindow():
                continue
            for action in actions.values():
                if (
                    shiboken6.isValid(action)
                    and action.isEnabled()
                    and action.isVisible()
                    and key in action.shortcuts()
                ):
                    return action
        return None


def _alive(widget: QWidget) -> bool:
    return shiboken6.isValid(widget)


def shortcut_bindings() -> ShortcutBindings:
    """Return the application's bindings, installing them on first use."""
    app = QApplication.instance()
    if not isinstance(app, QApplication):
        raise RuntimeError("Shortcuts need a running QApplication")

    bindings = app.findChild(ShortcutBindings, "shortcut_bindings")
    if bindings is None:
        bindings = ShortcutBindings(app)
        bindings.setObjectName("shortcut_bindings")
        app.installEventFilter(bindings)
    return bindings


def bind_shortcuts(
    scope: Scope, window: QWidget, actions: Mapping[str, QAction]
) -> None:
    shortcut_bindings().bind(scope, window, actions)
