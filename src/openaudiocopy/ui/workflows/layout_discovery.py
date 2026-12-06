"""Compact progress display for gap and index discovery."""

from PySide6.QtCore import Qt, Signal, Slot
from PySide6.QtWidgets import QLabel, QLayout, QPushButton, QVBoxLayout, QWidget

from openaudiocopy.application.layout import discover_drive_layout
from openaudiocopy.core.devices import AudioDrive
from openaudiocopy.core.layout.discovery import DiscoveryProgress, LayoutDiscoveryResult
from openaudiocopy.core.layout.settings import GapSettings
from openaudiocopy.devices.hardware.gap_settings import GapSettingsStore
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult


class LayoutDiscoveryDialog(TaskDialog):
    phase = Signal(object)

    def __init__(
        self,
        drive: AudioDrive,
        parent: QWidget | None = None,
        *,
        include_indices: bool = False,
        settings: GapSettings | None = None,
        store: GapSettingsStore | None = None,
    ) -> None:
        super().__init__(parent)
        self.drive = drive
        self.include_indices = include_indices
        self.settings = settings
        self.store = store
        self.discovery: LayoutDiscoveryResult | None = None
        self.error = ""
        self._started = False
        self._dismissed = False
        self.setWindowTitle("Detect Gaps")
        self.setMinimumWidth(300)
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)

        pending_gap = next(
            (track for track in drive.layout.tracks if not track.pregap_known), None
        )
        first_track = pending_gap or drive.layout.tracks[0]
        heading = "Detecting Pre-Track Gaps"
        detail = f"Track  {first_track.number}"
        if include_indices and pending_gap is None:
            first_track = next(
                (track for track in drive.layout.tracks if not track.indices_complete),
                drive.layout.tracks[0],
            )
            heading = "Detecting Track Indices"
            detail = f"Track  {first_track.number}     Index  1"

        self.heading = QLabel(heading)
        self.heading.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.track_label = QLabel(detail)
        self.track_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setDefault(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 16)
        layout.setSpacing(14)
        layout.addWidget(self.heading)
        layout.addWidget(self.track_label)
        layout.addWidget(self.cancel_button, alignment=Qt.AlignmentFlag.AlignCenter)
        layout.setSizeConstraint(QLayout.SizeConstraint.SetFixedSize)

        self.cancel_button.clicked.connect(self.reject)
        self.phase.connect(self._progress, Qt.ConnectionType.QueuedConnection)

    def start(self) -> None:
        if self._started or self._dismissed:
            return
        self._started = True
        drive, report = self.drive, self.phase.emit
        include_indices = self.include_indices
        settings, store = self.settings, self.store
        self.runner.start(
            lambda cancel: discover_drive_layout(
                drive,
                cancel,
                include_indices=include_indices,
                progress=report,
                settings=settings,
                store=store,
            )
        )

    @Slot(object)
    def _progress(self, update: object) -> None:
        if not isinstance(update, DiscoveryProgress) or not self.busy or self._closing:
            return
        if update.stage == "Indices":
            self.heading.setText("Detecting Track Indices")
        else:
            self.heading.setText("Detecting Pre-Track Gaps")
        detail = f"Track  {update.track_number}"
        if update.index_number is not None:
            detail += f"     Index  {update.index_number}"
        self.track_label.setText(detail)

    def task_finished(self, result: TaskResult) -> None:
        if result.error or result.cancelled:
            self.error = result.error
            self.reject()
            return
        if not isinstance(result.value, LayoutDiscoveryResult):
            raise TypeError("Invalid layout discovery result")

        self.discovery = result.value
        self.accept()

    def reject(self) -> None:
        if self.busy:
            self.cancel_button.setEnabled(False)
            self.track_label.setText("Stopping…")
        super().reject()

    def done(self, result: int) -> None:
        self._dismissed = True
        super().done(result)
