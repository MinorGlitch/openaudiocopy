"""Inline operation status that shares the selection's existing action row."""

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPainter, QPaintEvent
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QSizePolicy,
    QToolButton,
    QWidget,
)


class StatusMessage(QLabel):
    changed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(0)
        self.setFixedHeight(24)

    def setText(self, text: str) -> None:
        super().setText(text)
        self.setToolTip(text)
        self.setAccessibleDescription(text)
        self.changed.emit()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setPen(self.palette().windowText().color())
        text = self.fontMetrics().elidedText(
            " · ".join(self.text().splitlines()),
            Qt.TextElideMode.ElideRight,
            self.width(),
        )
        painter.drawText(
            self.rect(),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            text,
        )
        painter.end()


class EditorStatusBar(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(28)
        self.message = StatusMessage()
        self.progress = QProgressBar()
        self.progress.setFixedSize(96, 8)
        self.progress.setTextVisible(False)
        self.progress.hide()
        self.cancel = QToolButton()
        self.cancel.setText("Cancel")
        self.cancel.setAccessibleName("Cancel operation")
        self.cancel.setFixedHeight(24)
        self.cancel.hide()
        self.details = QToolButton()
        self.details.setText("Details…")
        self.details.setFixedHeight(24)
        self.details.hide()

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addWidget(self.message, 1)
        layout.addWidget(self.progress)
        layout.addWidget(self.cancel)
        layout.addWidget(self.details)

        self.message.changed.connect(self._message_changed)
        self.details.clicked.connect(self.show_details)

    def _message_changed(self) -> None:
        self.details.setVisible(bool(self.message.text()))

    def show_details(self) -> None:
        if self.message.text():
            box = QMessageBox(self)
            box.setWindowTitle("Operation details")
            box.setTextFormat(Qt.TextFormat.PlainText)
            box.setText(self.message.text())
            box.exec()
