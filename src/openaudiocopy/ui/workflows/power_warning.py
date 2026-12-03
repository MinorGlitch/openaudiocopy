"""EAC's countdown before shutting down, restarting or hibernating."""

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.application.power import (
    COUNTDOWN_SECONDS,
    WARNING_TITLES,
    WARNING_VERBS,
    PowerAction,
)


class PowerWarningDialog(QDialog):
    """Counts down; accepted when the time runs out, rejected by Cancel."""

    def __init__(
        self,
        action: PowerAction,
        parent: QWidget | None = None,
        *,
        seconds: int = COUNTDOWN_SECONDS,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(WARNING_TITLES[action])
        self.action = action
        self.remaining = seconds

        self.countdown = QLabel()
        notice = QLabel(
            f"Press Cancel to prevent the computer being {WARNING_VERBS[action]} "
            "and to return to OpenAudioCopy."
        )
        notice.setWordWrap(True)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)

        layout = QVBoxLayout(self)
        layout.addWidget(self.countdown)
        layout.addWidget(notice)
        layout.addWidget(buttons)

        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self._tick)
        buttons.rejected.connect(self.reject)
        self._show_remaining()
        self.timer.start()

    def _show_remaining(self) -> None:
        self.countdown.setText(
            f"The computer will be {WARNING_VERBS[self.action]} in "
            f"{self.remaining} seconds!"
        )

    def _tick(self) -> None:
        self.remaining -= 1
        if self.remaining <= 0:
            self.timer.stop()
            self.accept()
            return
        self._show_remaining()

    def done(self, result: int) -> None:
        self.timer.stop()
        super().done(result)
