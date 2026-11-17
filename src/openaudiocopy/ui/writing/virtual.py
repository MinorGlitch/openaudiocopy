"""Secondary media controls for the isolated virtual recorder."""

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.demo.writing import CONDITIONS


class VirtualDiscDialog(QDialog):
    insert_requested = Signal(str)
    close_tray_requested = Signal()
    album_requested = Signal()

    def __init__(self, parent: QWidget, *, album: bool = False) -> None:
        super().__init__(parent)
        self.setWindowTitle("Virtual disc")
        self.condition = QComboBox()
        self.condition.addItems(CONDITIONS)
        self.insert = QPushButton("Insert virtual disc")
        self.close_tray = QPushButton("Close virtual tray")
        self.album = QPushButton("Add virtual album")
        self.album.setVisible(album)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)

        layout = QVBoxLayout(self)
        media = QFormLayout()
        media.addRow("Disc", self.condition)
        layout.addLayout(media)
        layout.addWidget(self.insert)
        layout.addWidget(self.close_tray)
        layout.addWidget(self.album)
        layout.addWidget(buttons)

        self.insert.clicked.connect(self._insert)
        self.close_tray.clicked.connect(self._close_tray)
        self.album.clicked.connect(self._album)
        buttons.rejected.connect(self.reject)

    def _insert(self) -> None:
        selected = self.condition.currentText()
        self.accept()
        self.insert_requested.emit(selected)

    def _close_tray(self) -> None:
        self.accept()
        self.close_tray_requested.emit()

    def _album(self) -> None:
        self.accept()
        self.album_requested.emit()
