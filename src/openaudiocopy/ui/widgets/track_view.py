"""Track view: keyboard editing, multi-row checking, and row highlighting."""

from PySide6.QtCore import (
    QAbstractItemModel,
    QEvent,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QDropEvent,
    QKeyEvent,
    QMouseEvent,
    QPalette,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHeaderView,
    QLineEdit,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableView,
    QWidget,
)

from openaudiocopy.library.repository import NameSuggestions
from openaudiocopy.ui.models.tracks import Column, TrackModel
from openaudiocopy.ui.widgets.name_completion import name_completer, popup_open


class TrackView(QTableView):
    # A click on a track's Lyrics cell, as in EAC, by row.
    lyrics_requested = Signal(int)

    def __init__(self, model: TrackModel) -> None:
        super().__init__()

        self.track_model = model
        self.setObjectName("trackTable")
        self.setAccessibleName("CD tracks")
        self.setModel(model)

        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
        )

        # Tracks are dragged to a new place in the list, as in EAC.
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setDragDropOverwriteMode(False)
        self.setDropIndicatorShown(True)

        self.setShowGrid(True)
        self.setAlternatingRowColors(True)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)

        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(24)

        self.horizontalHeader().setHighlightSections(False)
        self.horizontalHeader().setSectionsMovable(True)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.horizontalHeader().setMinimumSectionSize(45)

        widths = (
            76,
            244,
            172,
            170,
            120,
            112,
            100,
            100,
            100,
            110,
            100,
            100,
            50,
            100,
            120,
            80,
        )

        for column, width in enumerate(widths):
            self.setColumnWidth(column, width)

        self.setItemDelegateForColumn(Column.TRACK, TrackCheckDelegate(self))
        self.names = NameSuggestions()
        for column in (Column.TITLE, Column.ARTIST, Column.COMPOSER):
            self.setItemDelegateForColumn(column, TextCellDelegate(self))
        self._update_grid_style()

        self.clicked.connect(self._clicked)

    def _clicked(self, index: QModelIndex) -> None:
        if index.column() == Column.LYRICS:
            self.lyrics_requested.emit(index.row())

    def _update_grid_style(self) -> None:
        # Use one opaque border color for Qt's grid and header sections. Native
        # macOS header separators are inset and cannot join the body grid.
        base = self.palette().color(QPalette.ColorRole.Base)
        text = self.palette().color(QPalette.ColorRole.Text)
        selected_text = self.palette().color(
            QPalette.ColorGroup.Active,
            QPalette.ColorRole.HighlightedText,
        )

        border = QColor.fromRgbF(
            base.redF() * 0.8 + text.redF() * 0.2,
            base.greenF() * 0.8 + text.greenF() * 0.2,
            base.blueF() * 0.8 + text.blueF() * 0.2,
        ).name()

        stylesheet = f"""
            QTableView#trackTable {{
                gridline-color: {border};
                outline: 0;
            }}
            QTableView#trackTable::item {{
                border: 2px solid transparent;
            }}
            QTableView#trackTable::item:focus {{
                border-color: {text.name()};
            }}
            QTableView#trackTable::item:focus:selected {{
                border-color: {selected_text.name()};
            }}
            QTableView#trackTable QHeaderView::section {{
                background-color: palette(button);
                border: 0;
                border-right: 1px solid {border};
                border-bottom: 1px solid {border};
                padding: 3px 4px;
            }}
        """

        if self.styleSheet() != stylesheet:
            self.setStyleSheet(stylesheet)

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)

        if event.type() == QEvent.Type.PaletteChange:
            self._update_grid_style()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        super().mousePressEvent(event)

        if (
            event.button() == Qt.MouseButton.LeftButton
            and event.modifiers() == Qt.KeyboardModifier.NoModifier
            and not self.indexAt(event.position().toPoint()).isValid()
        ):
            # Qt clears the selection on a blank click but keeps the current
            # cell, which would leave its focus border visible.
            self.selectionModel().clearCurrentIndex()

    def wheelEvent(self, event: QWheelEvent) -> None:
        pixels = event.pixelDelta()

        if pixels.isNull() or event.modifiers() != Qt.KeyboardModifier.NoModifier:
            super().wheelEvent(event)
            return

        # Preserve trackpad precision and OS-provided momentum. Qt's scrollbar
        # wheel handling otherwise scales angle deltas by the row/column step.
        moved = False
        horizontal_delta = pixels.x()

        if self.layoutDirection() == Qt.LayoutDirection.RightToLeft:
            horizontal_delta = -horizontal_delta

        for scrollbar, delta in (
            (self.horizontalScrollBar(), horizontal_delta),
            (self.verticalScrollBar(), pixels.y()),
        ):
            before = scrollbar.value()
            scrollbar.setValue(before - delta)
            moved |= scrollbar.value() != before

        event.setAccepted(moved)

    def dropEvent(self, event: QDropEvent) -> None:
        if event.source() is not self:
            event.ignore()
            return

        rows = self.selected_rows()
        target = self.indexAt(event.position().toPoint())
        position = self.dropIndicatorPosition()
        if not target.isValid() or position == self.DropIndicatorPosition.OnViewport:
            before = self.track_model.rowCount()
        elif position == self.DropIndicatorPosition.BelowItem:
            before = target.row() + 1
        elif position == self.DropIndicatorPosition.OnItem and target.row() > max(
            rows, default=-1
        ):
            # Dropped onto a later track, the dragged track takes its place.
            before = target.row() + 1
        else:
            before = target.row()
        self.track_model.move_rows(rows, before)

        # The model has moved the rows; the view must not remove anything.
        event.setDropAction(Qt.DropAction.IgnoreAction)
        event.accept()

    def selected_rows(self) -> list[int]:
        return [index.row() for index in self.selectionModel().selectedRows()]

    def rename_current(self) -> None:
        """F2 edits the highlighted track's title, else the first track's."""
        current = self.currentIndex()
        row = current.row() if current.isValid() else 0
        self.edit_cell(row, Column.TITLE)

    def edit_cell(self, row: int, column: int) -> None:
        if not 0 <= row < self.track_model.rowCount():
            return
        index = self.track_model.index(row, column)
        self.setCurrentIndex(index)
        self.setFocus()
        self.edit(index)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Space and self.selected_rows():
            rows = self.selected_rows()
            checked = not all(self.track_model.tracks[row].checked for row in rows)

            self.track_model.check_rows(rows, checked)
            event.accept()
        elif event.key() == Qt.Key.Key_F2:
            self.rename_current()
            event.accept()
        else:
            super().keyPressEvent(event)


class TrackCheckDelegate(QStyledItemDelegate):
    def __init__(self, view: TrackView) -> None:
        super().__init__(view)

        self.view = view

    def editorEvent(
        self,
        event: QEvent,
        model: QAbstractItemModel,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> bool:
        before = model.data(index, Qt.ItemDataRole.CheckStateRole)
        handled = super().editorEvent(event, model, option, index)
        after = model.data(index, Qt.ItemDataRole.CheckStateRole)

        selected = self.view.selected_rows()

        if before != after and index.row() in selected:
            self.view.track_model.check_rows(selected, after == Qt.CheckState.Checked)

        return handled


class TextCellDelegate(QStyledItemDelegate):
    """Title, artist and composer cells.

    Artist and composer suggest names while typing. Return keeps the edit and
    opens the same column on the next track, Shift+Return on the previous one,
    as in EAC.
    """

    def __init__(self, view: TrackView) -> None:
        super().__init__(view)
        self.view = view
        self.cells: dict[QWidget, QPersistentModelIndex] = {}

    def createEditor(
        self,
        parent: QWidget,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> QWidget:
        editor = super().createEditor(parent, option, index)
        if isinstance(editor, QLineEdit) and index.column() != Column.TITLE:
            names = self.view.names
            if index.column() == Column.ARTIST:
                suggestions = names.artists
            else:
                suggestions = names.composers
            editor.setCompleter(name_completer(suggestions, editor))
        self.cells[editor] = QPersistentModelIndex(index)
        editor.destroyed.connect(lambda: self.cells.pop(editor, None))
        return editor

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if (
            isinstance(watched, QLineEdit)
            and isinstance(event, QKeyEvent)
            and event.type() == QEvent.Type.KeyPress
            and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
            and not popup_open(watched)
            and watched in self.cells
        ):
            index = self.cells[watched]
            step = -1 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1
            self.commitData.emit(watched)
            self.closeEditor.emit(watched, QStyledItemDelegate.EndEditHint.NoHint)
            row, column = index.row() + step, index.column()
            QTimer.singleShot(0, self.view, lambda: self.view.edit_cell(row, column))
            return True
        return super().eventFilter(watched, event)
