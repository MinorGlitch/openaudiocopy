"""Staged extended-track text editing, without a metadata provider dependency."""

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)


class ExtendedInformationDialog(QDialog):
    def __init__(
        self, track_title: str, text: str, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)

        self.setWindowTitle("Extended Information")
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
