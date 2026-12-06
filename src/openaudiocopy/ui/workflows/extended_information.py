"""Staged extended-track text editing, without a metadata provider dependency."""

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.ui.state import Track


class ExtendedInformationDialog(QDialog):
    def __init__(
        self, track_title: str, text: str, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)

        self.setWindowTitle("Extended Track Information")
        self.resize(560, 330)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(f"Extended information for {track_title}"))

        self.editor = QPlainTextEdit(text)
        self.editor.setAccessibleName("Extended track information")
        layout.addWidget(self.editor)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    @property
    def text(self) -> str:
        return self.editor.toPlainText()


class TrackChooserDialog(QDialog):
    """Edit Extended Track Information: choose a track, then edit its text.

    As in EAC, Extended is the default button and the window stays open, so
    several tracks can be edited in turn; OK closes it.
    """

    extended_requested = Signal(int)

    def __init__(
        self,
        tracks: list[Track],
        selected: int = 0,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)

        self.setWindowTitle("Edit extended track information")
        self.resize(460, 420)
        self.tracks = tracks

        self.list = QListWidget()
        self.list.setAccessibleName("Tracks")
        for _track in tracks:
            self.list.addItem(QListWidgetItem())
        self.refresh()
        self.list.setCurrentRow(max(0, min(selected, len(tracks) - 1)))

        self.extended = QPushButton("Extended")
        self.extended.setDefault(True)
        self.ok = QPushButton("OK")
        self.ok.setAutoDefault(False)

        buttons = QHBoxLayout()
        buttons.addWidget(self.extended)
        buttons.addStretch()
        buttons.addWidget(self.ok)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Please select track"))
        layout.addWidget(self.list)
        layout.addLayout(buttons)

        self.extended.clicked.connect(self._request)
        self.list.itemDoubleClicked.connect(lambda _item: self._request())
        self.ok.clicked.connect(self.accept)

    def refresh(self) -> None:
        """Show each track, in bold when it has extended information."""
        for row, track in enumerate(self.tracks):
            item = self.list.item(row)
            assert item is not None
            item.setText(f"Track {track.number:02d} · {track.title}")
            font = item.font()
            font.setBold(bool(track.extended.strip()))
            item.setFont(font)
            item.setToolTip(
                "Has extended information" if track.extended.strip() else ""
            )

    def _request(self) -> None:
        row = self.list.currentRow()
        if 0 <= row < len(self.tracks):
            self.extended_requested.emit(row)
