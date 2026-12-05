"""Suggestions while typing an artist or composer, and EAC's Return navigation."""

from collections.abc import Callable, Sequence

from PySide6.QtCore import QEvent, QObject, QStringListModel, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QComboBox,
    QCompleter,
    QLineEdit,
    QWidget,
)

# Rows the suggestion list shows before it scrolls.
VISIBLE_SUGGESTIONS = 12


def name_completer(names: Sequence[str], parent: QObject) -> QCompleter:
    """As in EAC, any part of a name matches, whatever its letter case.

    Names come most used first and keep that order in the list.
    """
    completer = QCompleter(parent)
    # The completer owns its list, so the list lives as long as it does.
    completer.setModel(QStringListModel(list(names), completer))
    completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
    completer.setFilterMode(Qt.MatchFlag.MatchContains)
    completer.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
    completer.setModelSorting(QCompleter.ModelSorting.UnsortedModel)
    completer.setMaxVisibleItems(VISIBLE_SUGGESTIONS)
    return completer


def set_names(completer: QCompleter, names: Sequence[str]) -> None:
    model = completer.model()
    if isinstance(model, QStringListModel):
        model.setStringList(list(names))


def popup_open(widget: QObject) -> bool:
    """A suggestion list is open, so Return picks a name rather than moving on."""
    editor = widget.lineEdit() if isinstance(widget, QComboBox) else widget
    if not isinstance(editor, QLineEdit):
        return False
    completer = editor.completer()
    popup = completer.popup() if completer is not None else None
    return popup is not None and popup.isVisible()


class ReturnNavigation(QObject):
    """Return moves to the next field and Shift+Return back, as in EAC's header.

    After the last field, `finished` is called; it opens the track list.
    """

    def __init__(
        self,
        fields: Sequence[QWidget],
        finished: Callable[[], None],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.fields = list(fields)
        self.finished = finished
        for field in self.fields:
            field.installEventFilter(self)
            # Key presses reach the editor inside a combo or spin box.
            inner = field.lineEdit() if isinstance(field, QComboBox) else None
            if inner is None and isinstance(field, QAbstractSpinBox):
                inner = field.findChild(QLineEdit)
            if inner is not None:
                inner.installEventFilter(self)

    def _field_of(self, watched: QObject) -> int | None:
        for position, field in enumerate(self.fields):
            if watched is field or watched.parent() is field:
                return position
        return None

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() != QEvent.Type.KeyPress or not isinstance(event, QKeyEvent):
            return False
        if event.key() not in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            return False
        position = self._field_of(watched)
        if position is None or popup_open(self.fields[position]):
            return False

        backwards = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        target = position - 1 if backwards else position + 1
        if target >= len(self.fields):
            self.finished()
        elif target >= 0:
            self._enter(self.fields[target])
        return True

    @staticmethod
    def _enter(field: QWidget) -> None:
        field.setFocus(Qt.FocusReason.TabFocusReason)
        # Entering a field selects its text, so typing replaces it.
        if isinstance(field, QLineEdit | QAbstractSpinBox):
            field.selectAll()
        elif isinstance(field, QComboBox):
            editor = field.lineEdit()
            if editor is not None:
                editor.selectAll()
