"""Compact first-pregap notice beside the ordinary track list."""

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)


class HiddenAudioNotice(QWidget):
    analyze_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        self.summary = QLabel()
        self.disposition = QLabel()
        self.disposition.setToolTip(
            "Applies to ordinary track copies. Images include the discovered first "
            "pregap; range and index copies use their selected audio."
        )
        self.analyze = QPushButton("Analyze…")
        self.analyze.setAutoDefault(False)

        text = QVBoxLayout()
        text.setSpacing(0)
        text.addWidget(self.summary)
        text.addWidget(self.disposition)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 2, 0, 2)
        layout.addLayout(text, 1)
        layout.addWidget(self.analyze)

        self.analyze.clicked.connect(self.analyze_requested)
        self.hide()
