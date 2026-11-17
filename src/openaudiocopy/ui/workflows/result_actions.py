"""Optional recovery actions below the ordinary extraction report."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QToolButton, QVBoxLayout, QWidget


class ResultActions(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)

        self.toggle = QToolButton()
        self.toggle.setText("Recovery options")
        self.toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.toggle.setCheckable(True)
        self.toggle.setArrowType(Qt.ArrowType.RightArrow)
        self.content = QWidget()
        self.content.hide()
        self.panel_layout = QVBoxLayout(self.content)
        self.panel_layout.setContentsMargins(0, 4, 0, 0)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.toggle)
        layout.addWidget(self.content)

        self.toggle.toggled.connect(self._expanded)
        self.hide()

    def _expanded(self, expanded: bool) -> None:
        self.content.setVisible(expanded)
        self.toggle.setArrowType(
            Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow
        )

    def set_busy(self, busy: bool) -> None:
        if busy:
            self.toggle.setChecked(True)
        self.toggle.setEnabled(not busy)
