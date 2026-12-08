"""Shortcuts on the windows' menus and the Shortcuts options page."""

from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QMessageBox
from pytestqt.qtbot import QtBot

from openaudiocopy.core.shortcuts import (
    BY_KEY,
    COMMANDS,
    DEFAULT,
    Platform,
    Scope,
    default_keys,
)
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.editor.menus import EDITOR_MENUS
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.menus import MENUS, Command, Menu
from openaudiocopy.ui.settings import SettingsDialog
from openaudiocopy.ui.settings.shortcuts import ShortcutsPage, command_labels
from openaudiocopy.ui.shortcuts import shortcut_bindings
from openaudiocopy.ui.theme import apply_preferences
from openaudiocopy.ui.writing.menus import LAYOUT_MENUS


@pytest.fixture
def settings(tmp_path: Path) -> Preferences:
    return Preferences(tmp_path / "current.cfg")


@pytest.fixture
def window(qtbot: QtBot, settings: Preferences) -> MainWindow:
    widget = MainWindow(settings=settings)
    qtbot.addWidget(widget)
    widget.show()
    widget.activateWindow()
    qtbot.waitUntil(widget.isActiveWindow)
    return widget


def main_names(items: tuple[Command | Menu | None, ...]) -> set[str]:
    names: set[str] = set()
    for item in items:
        if isinstance(item, Menu):
            names |= main_names(item.items)
        elif isinstance(item, Command):
            names.add(item.name)
    return names


def test_every_menu_command_has_a_catalog_entry_and_no_more() -> None:
    menus = {
        Scope.MAIN: set().union(*(main_names(menu.items) for menu in MENUS)),
        Scope.EDITOR: {
            item.name for _, items in EDITOR_MENUS for item in items if item
        },
        Scope.LAYOUT: {item[0] for _, items in LAYOUT_MENUS for item in items if item},
    }

    for scope, names in menus.items():
        assert names == {c.name for c in COMMANDS if c.scope is scope}, scope
    assert set(command_labels()) == set(COMMANDS)


def test_main_window_uses_eac_keys(window: MainWindow) -> None:
    actions = window.menus.actions
    platform = shortcut_bindings().platform

    for name, action in actions.items():
        expected = default_keys(BY_KEY[Scope.MAIN, name], platform)
        assert [key.toString() for key in action.shortcuts()] == list(expected)
    assert actions["compare_wavs"].shortcut() == QKeySequence(
        default_keys(BY_KEY[Scope.MAIN, "compare_wavs"], platform)[0]
    )


def test_a_command_key_wins_over_a_menu_letter(
    window: MainWindow, qtbot: QtBot
) -> None:
    # Alt+A is EAC's tag editor key and also the letter of the Action menu.
    # On macOS it is ⌥⌘A and meets no menu letter, so Windows keys are used.
    bindings = shortcut_bindings()
    bindings.platform = Platform.WINDOWS
    bindings.refresh(None)
    triggered: list[bool] = []
    action = window.menus.actions["tag_files"]
    action.triggered.disconnect()
    action.triggered.connect(lambda: triggered.append(True))

    assert action.shortcut().toString() == "Alt+A"
    qtbot.keyClick(window, Qt.Key.Key_A, Qt.KeyboardModifier.AltModifier)

    assert triggered == [True]


def test_saved_keys_reach_open_windows(
    window: MainWindow, settings: Preferences
) -> None:
    command = BY_KEY[Scope.MAIN, "compare_wavs"]

    settings.update({command.setting_key: "Ctrl+Shift+W"})
    apply_preferences(settings)

    assert window.menus.actions["compare_wavs"].shortcut().toString() == "Ctrl+Shift+W"

    settings.update({command.setting_key: ""})
    apply_preferences(settings)

    assert window.menus.actions["compare_wavs"].shortcuts() == []


def shortcuts_page(
    qtbot: QtBot, settings: Preferences
) -> tuple[SettingsDialog, ShortcutsPage]:
    dialog = SettingsDialog("eac", settings=settings)
    qtbot.addWidget(dialog)
    dialog.show_page("Shortcuts")
    page = dialog.pages["Shortcuts"]
    assert isinstance(page, ShortcutsPage)
    return dialog, page


def test_page_saves_only_changed_commands(qtbot: QtBot, settings: Preferences) -> None:
    dialog, page = shortcuts_page(qtbot, settings)
    command = BY_KEY[Scope.EDITOR, "redo"]

    page.select(command)
    page.second_key.setKeySequence(QKeySequence("Ctrl+Y"))
    page.second_key.editingFinished.emit()
    dialog.accept()

    assert settings.get(command.setting_key) == "Ctrl+Shift+Z; Ctrl+Y"
    assert settings.get(BY_KEY[Scope.EDITOR, "undo"].setting_key) == DEFAULT


def test_page_refuses_a_key_used_twice_in_one_window(
    qtbot: QtBot, settings: Preferences, monkeypatch: pytest.MonkeyPatch
) -> None:
    warnings: list[str] = []
    monkeypatch.setattr(
        QMessageBox, "warning", lambda _parent, _title, text: warnings.append(text)
    )
    dialog, page = shortcuts_page(qtbot, settings)
    compare = BY_KEY[Scope.MAIN, "compare_wavs"]
    # Alt+T on Windows and Linux, ⌥⌘T on macOS.
    platform = shortcut_bindings().platform
    (taken,) = default_keys(BY_KEY[Scope.MAIN, "extended_information"], platform)

    page.set_keys(compare, (taken,))

    assert "Edit Extended Track Information" in page.items[compare].text(2)
    dialog.accept()
    assert dialog.result() != SettingsDialog.DialogCode.Accepted
    assert taken in warnings[0]
    assert settings.get(compare.setting_key) == DEFAULT


def test_page_refuses_a_key_that_types_text(
    qtbot: QtBot, settings: Preferences
) -> None:
    _dialog, page = shortcuts_page(qtbot, settings)
    command = BY_KEY[Scope.LAYOUT, "write"]

    page.select(command)
    page.first_key.setKeySequence(QKeySequence(Qt.Key.Key_W))
    page.first_key.editingFinished.emit()

    assert page.keys[command] == ()
    assert "typed as text" in page.note.text()


def test_page_filters_commands_and_restores_defaults(
    qtbot: QtBot, settings: Preferences
) -> None:
    _dialog, page = shortcuts_page(qtbot, settings)
    compare = BY_KEY[Scope.MAIN, "compare_wavs"]

    page.filter.setText("compare")
    shown = [command for command, item in page.items.items() if not item.isHidden()]
    assert shown == [compare]

    page.set_keys(compare, ())
    page.all_defaults_button.click()
    assert page.keys[compare] == default_keys(compare, page.platform)
