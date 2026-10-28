"""Cancellable analysis progress preview."""

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QDialog, QLabel, QPushButton, QVBoxLayout, QWidget


class AnalyzingDialog(QDialog):
    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        title: str = "Detecting Pre-Track Gaps",
        track_count: int = 1,
        demo: bool = True,
    ) -> None:
        super().__init__(parent)

        self.setWindowTitle("Analyzing")
        self.setMinimumWidth(300)
        self.track_count = max(1, track_count)
        self.current_track = 1
        self.demo = demo
        self.completed = False
        self._running = False

        layout = QVBoxLayout(self)
        self.heading = QLabel(title)
        self.heading.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.heading.setWordWrap(True)

        self.track_label = QLabel("Track 1")
        self.track_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.heading)
        layout.addWidget(self.track_label)

        label = QLabel(
            "UI preview. No drive analysis is performed."
            if demo
            else "Drive backend unavailable."
        )
        label.setWordWrap(True)
        layout.addWidget(label)

        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.clicked.connect(self.reject)
        layout.addWidget(self.cancel_button, alignment=Qt.AlignmentFlag.AlignCenter)

        self.timer = QTimer(self)
        self.timer.setInterval(500)
        self.timer.timeout.connect(self.advance)

    def start(self) -> None:
        if self.demo and not self.completed:
            self._running = True
            self.timer.start()

    def advance(self) -> None:
        if not self._running or not self.demo or self.completed:
            return

        if self.current_track >= self.track_count:
            self.completed = True
            self.timer.stop()
            self.accept()
        else:
            self.current_track += 1
            self.track_label.setText(f"Track {self.current_track}")

    def done(self, result: int) -> None:
        self._running = False
        self.timer.stop()
        super().done(result)
