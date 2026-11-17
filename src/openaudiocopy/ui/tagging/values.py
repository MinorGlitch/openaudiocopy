"""Edit each tag value separately so embedded line breaks remain text."""

from PySide6.QtWidgets import (
    QHBoxLayout,
    QListWidget,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


class TagValuesEditor(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._values: list[str] = []
        self.list = QListWidget()
        self.list.setMaximumHeight(100)
        self.list.setAccessibleName("Separate tag values")
        self.text = QPlainTextEdit()
        self.text.setAccessibleName("Selected tag value")
        self.add = QPushButton("Add value")
        self.remove = QPushButton("Remove value")

        buttons = QHBoxLayout()
        buttons.addWidget(self.add)
        buttons.addWidget(self.remove)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.list)
        layout.addLayout(buttons)
        layout.addWidget(self.text, 1)

        self.list.currentRowChanged.connect(self._select)
        self.text.textChanged.connect(self._edit)
        self.add.clicked.connect(self.add_value)
        self.remove.clicked.connect(self.remove_value)
        self.set_values(())

    def values(self) -> tuple[str, ...]:
        return tuple(self._values)

    def set_values(self, values: tuple[str, ...]) -> None:
        self._values = list(values)
        self.list.blockSignals(True)
        self.list.clear()
        self.list.addItems([self._label(i) for i in range(len(values))])
        self.list.blockSignals(False)
        self.list.setCurrentRow(0 if values else -1)
        self._select(self.list.currentRow())

    def _label(self, row: int) -> str:
        preview = " ".join(self._values[row].split())[:100]
        return f"{row + 1}. {preview}" if preview else f"{row + 1}. (empty)"

    def _select(self, row: int) -> None:
        self.text.blockSignals(True)
        self.text.setPlainText(self._values[row] if row >= 0 else "")
        self.text.blockSignals(False)
        self.text.setEnabled(row >= 0)
        self.remove.setEnabled(row >= 0)

    def _edit(self) -> None:
        row = self.list.currentRow()
        if row >= 0:
            self._values[row] = self.text.toPlainText()
            self.list.item(row).setText(self._label(row))

    def add_value(self) -> None:
        self._values.append("")
        row = len(self._values) - 1
        self.list.addItem(self._label(row))
        self.list.setCurrentRow(row)
        self.text.setFocus()

    def remove_value(self) -> None:
        row = self.list.currentRow()
        if row >= 0:
            values = self._values[:row] + self._values[row + 1 :]
            self.set_values(tuple(values))
            self.list.setCurrentRow(min(row, len(values) - 1))
