"""Edit track lyrics: EAC's dialog behind the track list's Lyrics column."""

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

# EAC's lyrics box holds 30,000 characters.
MAX_LYRICS = 30000


class LyricsDialog(QDialog):
    def __init__(self, lyrics: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)

        self.setWindowTitle("Edit track lyrics")
        self.resize(420, 480)

        self.text = QPlainTextEdit(lyrics[:MAX_LYRICS])
        self.text.setAccessibleName("Track lyrics")
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )

        layout = QVBoxLayout(self)
        layout.addWidget(self.text)
        layout.addWidget(self.buttons)

        self.text.textChanged.connect(self._limit)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

        self.text.setFocus()

    def _limit(self) -> None:
        text = self.text.toPlainText()
        if len(text) <= MAX_LYRICS:
            return
        cursor = self.text.textCursor()
        position = min(cursor.position(), MAX_LYRICS)
        self.text.setPlainText(text[:MAX_LYRICS])
        cursor.setPosition(position)
        self.text.setTextCursor(cursor)

    def lyrics(self) -> str:
        return self.text.toPlainText()
