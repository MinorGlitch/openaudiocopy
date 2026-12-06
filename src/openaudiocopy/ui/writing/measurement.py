"""Offset measurement display driven only by the reader's actual results."""

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QGridLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)


class OffsetMeasurementDialog(QDialog):
    cancel_requested = Signal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("Measure Test Disc")
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setMinimumWidth(420)
        self.running = False
        self.heading = QLabel("Detecting sample offset")
        self.disc = QLabel("—")
        self.offset = QLabel("—")
        self.offset.setToolTip("Measured combined read/write shift")
        self.sections = QLabel("—")
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.status.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Minimum,
        )
        self.cancel = QPushButton("Cancel")
        self.close_button = QPushButton("OK")

        form = QGridLayout()
        form.setColumnStretch(1, 1)
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(10)
        for row, (title, value) in enumerate(
            (
                ("Found CD", self.disc),
                ("Sample offset", self.offset),
                ("Checked sections", self.sections),
            )
        ):
            form.addWidget(QLabel(title), row, 0)
            form.addWidget(value, row, 1)
        buttons = QDialogButtonBox()
        buttons.addButton(self.cancel, QDialogButtonBox.ButtonRole.RejectRole)
        buttons.addButton(self.close_button, QDialogButtonBox.ButtonRole.RejectRole)
        buttons.setMinimumHeight(
            max(button.sizeHint().height() for button in buttons.buttons())
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(14)
        layout.addWidget(self.heading)
        layout.addLayout(form)
        layout.addWidget(self.status)
        layout.addWidget(buttons)

        self.cancel.clicked.connect(self.request_cancel)
        self.close_button.clicked.connect(self.reject)

    def begin(self, sections: int) -> None:
        self.running = True
        self.disc.setText("Checking…")
        self.offset.setText("—")
        self.sections.setText(f"0 of {sections}")
        self.status.clear()
        self.status.hide()
        self.cancel.setEnabled(True)
        self.cancel.setDefault(True)
        self.cancel.show()
        self.close_button.setDefault(False)
        self.close_button.hide()
        self.adjustSize()
        self.show()

    def update_progress(self, completed: int, total: int) -> None:
        if self.running:
            self.sections.setText(f"{completed} of {total}")

    def finish(self, message: str, *, offset: int | None = None) -> None:
        self.running = False
        self.disc.setText("Offset test disc" if offset is not None else "Not confirmed")
        self.offset.setText("—" if offset is None else f"{offset:+d} samples")
        self.status.setText(message)
        self.status.setVisible(bool(message))
        self.cancel.hide()
        self.cancel.setDefault(False)
        self.close_button.show()
        self.close_button.setDefault(True)
        self.adjustSize()

    def request_cancel(self) -> None:
        if self.running:
            self.cancel.setEnabled(False)
            self.status.setText("Stopping…")
            self.status.show()
            self.adjustSize()
            self.cancel_requested.emit()

    def reject(self) -> None:
        if self.running:
            self.request_cancel()
        else:
            super().reject()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.running:
            self.request_cancel()
            event.ignore()
        else:
            super().closeEvent(event)
