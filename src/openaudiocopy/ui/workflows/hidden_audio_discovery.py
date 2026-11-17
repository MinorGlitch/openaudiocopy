"""Cancellable boundary discovery before inline hidden-audio playback or copying."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QLayout, QPushButton, QVBoxLayout, QWidget

from openaudiocopy.application.hidden_audio import (
    HiddenAudioDiscovery,
    discover_hidden_audio,
)
from openaudiocopy.core.devices import AudioDrive
from openaudiocopy.core.layout.settings import GapSettings
from openaudiocopy.devices.hardware.gap_settings import GapSettingsStore
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult


class HiddenAudioDiscoveryDialog(TaskDialog):
    def __init__(
        self,
        drive: AudioDrive,
        parent: QWidget,
        *,
        settings: GapSettings,
        store: GapSettingsStore | None,
    ) -> None:
        super().__init__(parent)
        self.drive = drive
        self.settings = settings
        self.store = store
        self.discovery: HiddenAudioDiscovery | None = None
        self.error = ""
        self._started = False
        self._dismissed = False
        self.setWindowTitle("Hidden Audio")

        self.message = QLabel("Checking the first-track pregap…")
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setDefault(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 16)
        layout.setSpacing(14)
        layout.addWidget(self.message)
        layout.addWidget(self.cancel_button, alignment=Qt.AlignmentFlag.AlignCenter)
        layout.setSizeConstraint(QLayout.SizeConstraint.SetFixedSize)

        self.cancel_button.clicked.connect(self.reject)

    def start(self) -> None:
        if self._started or self._dismissed:
            return
        self._started = True
        drive, settings, store = self.drive, self.settings, self.store
        self.runner.start(
            lambda cancel: discover_hidden_audio(
                drive, cancel, settings=settings, store=store
            )
        )

    def task_finished(self, result: TaskResult) -> None:
        if result.error or result.cancelled:
            self.error = result.error
            self.reject()
            return
        if not isinstance(result.value, HiddenAudioDiscovery):
            raise TypeError("Invalid hidden-audio discovery result")
        self.discovery = result.value
        self.accept()

    def reject(self) -> None:
        if self.busy:
            self.cancel_button.setEnabled(False)
            self.message.setText("Stopping…")
        super().reject()

    def done(self, result: int) -> None:
        self._dismissed = True
        super().done(result)
