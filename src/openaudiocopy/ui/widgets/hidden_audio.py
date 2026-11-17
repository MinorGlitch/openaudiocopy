"""Compact first-pregap notice beside the ordinary track list."""

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)


class HiddenAudioNotice(QWidget):
    analyze_requested = Signal()
    listen_requested = Signal()
    copy_requested = Signal(bool)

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
        self.listen = QPushButton("Listen")
        self.copy = QPushButton("Copy")
        for button in (self.analyze, self.listen, self.copy):
            button.setAutoDefault(False)

        menu = QMenu(self.copy)
        self.copy_wav = menu.addAction("WAV…")
        self.copy_compressed = menu.addAction("Compressed…")
        self.copy.setMenu(menu)

        text = QVBoxLayout()
        text.setSpacing(0)
        text.addWidget(self.summary)
        text.addWidget(self.disposition)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 2, 0, 2)
        layout.addLayout(text, 1)
        layout.addWidget(self.analyze)
        layout.addWidget(self.listen)
        layout.addWidget(self.copy)

        self.analyze.clicked.connect(self.analyze_requested)
        self.listen.clicked.connect(self.listen_requested)
        self.copy_wav.triggered.connect(lambda: self.copy_requested.emit(False))
        self.copy_compressed.triggered.connect(lambda: self.copy_requested.emit(True))
        self.hide()
