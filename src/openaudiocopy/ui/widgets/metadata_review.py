"""Per-field metadata review; geometry is displayed by the existing track view."""

from dataclasses import dataclass, replace

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHeaderView,
    QTableWidget,
    QTableWidgetItem,
)

from openaudiocopy.library.model import DiscRecord
from openaudiocopy.metadata.selection import MetadataChange, changes, select_changes
from openaudiocopy.ui.state import UNTITLED_DISC, UNTITLED_VIRTUAL_DISC


@dataclass(frozen=True, slots=True)
class ReviewEdit:
    track: int
    field: str
    checked: bool
    text: str


class MetadataReview(QTableWidget):
    def __init__(self) -> None:
        super().__init__(0, 4)
        self.setHorizontalHeaderLabels(["Use", "Field", "Current", "Proposed"])
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )
        self.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.rows: tuple[MetadataChange, ...] = ()

    def populate(self, current: DiscRecord, candidate: DiscRecord) -> None:
        self.rows = changes(current, candidate)
        self.setRowCount(len(self.rows))
        for row, change in enumerate(self.rows):
            use = QTableWidgetItem()
            use.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
            empty = change.current in (
                "",
                UNTITLED_DISC,
                UNTITLED_VIRTUAL_DISC,
                f"Track {change.track:02d}",
            )
            use.setCheckState(
                Qt.CheckState.Checked
                if empty or change.current == change.proposed
                else Qt.CheckState.Unchecked
            )
            self.setItem(row, 0, use)
            for column, value in enumerate(
                (change.label, change.current, change.proposed), 1
            ):
                item = QTableWidgetItem(value)
                if column < 3:
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.setItem(row, column, item)

    def _cell(self, row: int, column: int) -> QTableWidgetItem:
        item = self.item(row, column)
        assert item is not None
        return item

    def select_all(self) -> None:
        for row in range(self.rowCount()):
            self._cell(row, 0).setCheckState(Qt.CheckState.Checked)

    def draft(self) -> tuple[ReviewEdit, ...]:
        # Preserve unvalidated text as well as selections until Apply is requested.
        return tuple(
            ReviewEdit(
                track=change.track,
                field=change.field,
                checked=self._cell(row, 0).checkState() == Qt.CheckState.Checked,
                text=self._cell(row, 3).text(),
            )
            for row, change in enumerate(self.rows)
        )

    def restore(self, edits: tuple[ReviewEdit, ...]) -> None:
        saved = {(edit.track, edit.field): edit for edit in edits}
        for row, change in enumerate(self.rows):
            edit = saved.get((change.track, change.field))
            if edit is not None:
                self._cell(row, 0).setCheckState(
                    Qt.CheckState.Checked if edit.checked else Qt.CheckState.Unchecked
                )
                self._cell(row, 3).setText(edit.text)

    def clear_review(self) -> None:
        self.rows = ()
        self.setRowCount(0)

    def selected_record(self, current: DiscRecord, candidate: DiscRecord) -> DiscRecord:
        selected = tuple(
            replace(change, proposed=self._cell(row, 3).text())
            for row, change in enumerate(self.rows)
            if self._cell(row, 0).checkState() == Qt.CheckState.Checked
        )
        return select_changes(current, candidate, selected)
