"""The Shortcuts page: every command of every window and the keys that start it.

An OpenAudioCopy addition; EAC's keys cannot be changed. The defaults follow
the running system: on macOS EAC's Ctrl keys are on ⌘ and its Alt letters
on ⌥⌘. A key given to two commands of one window is refused on OK.
"""

from functools import partial

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QKeySequenceEdit,
    QLabel,
    QLineEdit,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QWidget,
)

from openaudiocopy.core.shortcuts import (
    BY_KEY,
    COMMANDS,
    SCOPE_TITLES,
    Conflict,
    Scope,
    ShortcutCommand,
    assignments,
    canonical_key,
    conflicts,
    default_keys,
    reserved_reason,
    saved_value,
)
from openaudiocopy.preferences.fields import SettingValue
from openaudiocopy.preferences.model import SettingsSource
from openaudiocopy.ui.editor.menus import EDITOR_MENUS
from openaudiocopy.ui.menus import MENUS, Command, Menu
from openaudiocopy.ui.shortcuts import shortcut_bindings
from openaudiocopy.ui.writing.menus import LAYOUT_MENUS

from .page import Binding, SettingsPage

COMMAND_ROLE = Qt.ItemDataRole.UserRole


def _plain(text: str) -> str:
    """Menu text without its mnemonic markers."""
    return text.replace("&&", "\0").replace("&", "").replace("\0", "&")


def command_labels() -> dict[ShortcutCommand, str]:
    """Name each command by where it is in its window's menus."""
    labels: dict[ShortcutCommand, str] = {}

    def main(items: tuple[Command | Menu | None, ...], path: tuple[str, ...]) -> None:
        for item in items:
            if isinstance(item, Menu):
                main(item.items, (*path, item.text))
            elif isinstance(item, Command):
                names = (*path, item.text)
                labels[BY_KEY[Scope.MAIN, item.name]] = " › ".join(map(_plain, names))

    for menu in MENUS:
        main(menu.items, (menu.text,))
    for title, items in EDITOR_MENUS:
        for item in items:
            if item is not None:
                command = BY_KEY[Scope.EDITOR, item.name]
                labels[command] = f"{title} › {_plain(item.text)}"
    for title, layout_items in LAYOUT_MENUS:
        for entry in layout_items:
            if entry is not None:
                name, text = entry
                command = BY_KEY[Scope.LAYOUT, name]
                labels[command] = f"{_plain(title)} › {_plain(text)}"
    return labels


def shown_keys(keys: tuple[str, ...]) -> str:
    """Write keys as this system shows them, such as ⌥⌘C on macOS."""
    return ", ".join(
        QKeySequence(key).toString(QKeySequence.SequenceFormat.NativeText)
        for key in keys
    )


class ShortcutsPage(SettingsPage):
    def __init__(self, settings: SettingsSource) -> None:
        super().__init__(settings, "shortcuts")

        self.platform = shortcut_bindings().platform
        self.labels = command_labels()
        self.keys = assignments(settings.get, self.platform)
        self.items: dict[ShortcutCommand, QTreeWidgetItem] = {}
        self._selected: ShortcutCommand | None = None
        self._conflicts: tuple[Conflict, ...] = ()

        self.label(
            "Choose the keys that start each command. A command can have two "
            "keys; within one window, each key can start only one command."
        )

        self.filter = QLineEdit()
        self.filter.setObjectName("shortcut_filter")
        self.filter.setPlaceholderText("Search commands and keys")
        self.filter.setClearButtonEnabled(True)
        self.content.addWidget(self.filter)

        self.tree = QTreeWidget()
        self.tree.setObjectName("shortcut_commands")
        self.tree.setHeaderLabels(("Command", "Keys", "Note"))
        self.tree.setRootIsDecorated(True)
        self.tree.setUniformRowHeights(True)
        header = self.tree.header()
        assert header is not None
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.setMinimumHeight(260)
        self.content.addWidget(self.tree, 1)

        self.first_key = self._key_edit("shortcut_first_key")
        self.second_key = self._key_edit("shortcut_second_key")
        self.clear_button = QPushButton("Clear")
        self.default_button = QPushButton("Default")
        self.all_defaults_button = QPushButton("Restore All Defaults")
        self.note = QLabel()
        self.note.setObjectName("shortcut_note")
        self.note.setWordWrap(True)

        editor = QWidget()
        row = QHBoxLayout(editor)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(QLabel("Key:"))
        row.addWidget(self.first_key, 1)
        row.addWidget(QLabel("Second key:"))
        row.addWidget(self.second_key, 1)
        row.addWidget(self.clear_button)
        row.addWidget(self.default_button)
        self.content.addWidget(editor)
        self.content.addWidget(self.note)
        self.content.addWidget(self.all_defaults_button, 0, Qt.AlignmentFlag.AlignLeft)

        self._fill_tree()
        for command in COMMANDS:
            self.bindings.append(
                Binding(command.setting_key, partial(self._saved, command))
            )

        self.filter.textChanged.connect(self._filter)
        self.tree.currentItemChanged.connect(lambda item, _old: self._select(item))
        self.first_key.editingFinished.connect(self._edited)
        self.second_key.editingFinished.connect(self._edited)
        self.clear_button.clicked.connect(lambda: self._set_selected(()))
        self.default_button.clicked.connect(self._default_selected)
        self.all_defaults_button.clicked.connect(self._all_defaults)

        self._refresh_notes()
        self._select(None)

    def _key_edit(self, name: str) -> QKeySequenceEdit:
        edit = QKeySequenceEdit()
        edit.setObjectName(name)
        edit.setMaximumSequenceLength(1)
        edit.setClearButtonEnabled(True)
        return edit

    def _fill_tree(self) -> None:
        for scope in Scope:
            root = QTreeWidgetItem((SCOPE_TITLES[scope],))
            root.setFlags(root.flags() & ~Qt.ItemFlag.ItemIsSelectable)
            self.tree.addTopLevelItem(root)
            for command in COMMANDS:
                if command.scope is not scope:
                    continue
                item = QTreeWidgetItem((self.labels[command], "", ""))
                item.setData(0, COMMAND_ROLE, command.setting_key)
                root.addChild(item)
                self.items[command] = item
            root.setExpanded(True)

    def _saved(self, command: ShortcutCommand) -> SettingValue:
        return saved_value(self.keys[command], command, self.platform)

    def command_for(self, item: QTreeWidgetItem | None) -> ShortcutCommand | None:
        if item is None:
            return None
        key = item.data(0, COMMAND_ROLE)
        return next((c for c in COMMANDS if c.setting_key == key), None)

    def select(self, command: ShortcutCommand) -> None:
        self.tree.setCurrentItem(self.items[command])

    def set_keys(self, command: ShortcutCommand, keys: tuple[str, ...]) -> None:
        self.keys[command] = tuple(dict.fromkeys(keys))
        self._refresh_notes()
        if command == self._selected:
            self._show(command)

    def _select(self, item: QTreeWidgetItem | None) -> None:
        self._selected = self.command_for(item)
        enabled = self._selected is not None
        for control in (
            self.first_key,
            self.second_key,
            self.clear_button,
            self.default_button,
        ):
            control.setEnabled(enabled)
        if self._selected is not None:
            self._show(self._selected)
        else:
            self.first_key.clear()
            self.second_key.clear()
            self.note.setText("Select a command to change its keys.")

    def _show(self, command: ShortcutCommand) -> None:
        keys = self.keys[command]
        for edit, index in ((self.first_key, 0), (self.second_key, 1)):
            edit.blockSignals(True)
            edit.setKeySequence(QKeySequence(keys[index]) if index < len(keys) else "")
            edit.blockSignals(False)
        self.note.setText(self._note(command, full=True))

    def _edited(self) -> None:
        command = self._selected
        if command is None:
            return

        keys = []
        for edit in (self.first_key, self.second_key):
            sequence = edit.keySequence()
            if sequence.isEmpty():
                continue
            text = sequence.toString(QKeySequence.SequenceFormat.PortableText)
            try:
                keys.append(canonical_key(text))
            except ValueError:
                self._show(command)
                self.note.setText(
                    f"{shown_keys((text,))} cannot be a shortcut: it is typed as "
                    "text. Use it with Ctrl, Alt or a function key."
                )
                return
        self.set_keys(command, tuple(keys))

    def _set_selected(self, keys: tuple[str, ...]) -> None:
        if self._selected is not None:
            self.set_keys(self._selected, keys)

    def _default_selected(self) -> None:
        if self._selected is not None:
            self.set_keys(self._selected, default_keys(self._selected, self.platform))

    def _all_defaults(self) -> None:
        for command in COMMANDS:
            self.keys[command] = default_keys(command, self.platform)
        self._refresh_notes()
        if self._selected is not None:
            self._show(self._selected)

    def _note(self, command: ShortcutCommand, *, full: bool = False) -> str:
        notes = []
        for conflict in self._conflicts:
            if command in conflict.commands:
                others = [c for c in conflict.commands if c != command]
                names = " and ".join(f"“{self.labels[other]}”" for other in others)
                notes.append(f"{shown_keys((conflict.key,))} also starts {names}.")
        for key in self.keys[command]:
            reason = reserved_reason(key, command.name, self.platform)
            if reason:
                notes.append(f"{shown_keys((key,))}: {reason}")
        if full and not notes:
            defaults = shown_keys(default_keys(command, self.platform)) or "none"
            return f"Default: {defaults}."
        return " ".join(notes)

    def _refresh_notes(self) -> None:
        self._conflicts = conflicts(self.keys)
        for command, item in self.items.items():
            item.setText(1, shown_keys(self.keys[command]))
            item.setText(2, self._note(command))
            item.setToolTip(2, item.text(2))
        self._filter(self.filter.text())

    def _filter(self, text: str) -> None:
        wanted = text.strip().casefold()
        for index in range(self.tree.topLevelItemCount()):
            root = self.tree.topLevelItem(index)
            assert root is not None
            shown = 0
            for child_index in range(root.childCount()):
                child = root.child(child_index)
                assert child is not None
                found = not wanted or any(
                    wanted in child.text(column).casefold() for column in (0, 1)
                )
                child.setHidden(not found)
                shown += found
            root.setHidden(shown == 0)


def shortcuts(settings: SettingsSource) -> SettingsPage:
    return ShortcutsPage(settings)
