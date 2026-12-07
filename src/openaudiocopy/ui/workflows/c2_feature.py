"""Examine C2 Feature: EAC's Drive C2 Feature Test window."""

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.devices.hardware.detection.c2_examination import (
    C2Examination,
    ExaminationProgress,
    examine_c2,
)
from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult

SEARCHING = "Searching C2 Errors..."
CANCELLED = "Test canceled - Up to now NO C2 errors found"


class C2FeatureDialog(TaskDialog):
    """Scans the loaded disc as soon as it opens, as EAC's window does.

    Cancel stops the scan and keeps the window open with what was found;
    once the scan has ended, the same button closes it.
    """

    scanned = Signal(object)

    def __init__(self, drive: HardwareDrive, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.drive = drive
        self.examination: C2Examination | None = None
        self.setWindowTitle("Drive C2 Feature Test")
        self.resize(400, 300)

        heading = QLabel("Detecting C2 Feature")
        heading.setToolTip(drive.info.name)
        self.status = QLabel(SEARCHING)
        self.status.setObjectName("c2_status")
        self.status.setFrameStyle(QFrame.Shape.Panel | QFrame.Shadow.Sunken)
        self.status.setMargin(3)
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setTextVisible(False)
        note = QLabel(
            "This test needs a damaged CD, for example one with many "
            "scratches. It looks for at least one place where the drive reports "
            "a C2 error. A drive that can report C2 errors will report one "
            "somewhere on such a CD."
        )
        note.setWordWrap(True)
        self.close_button = QPushButton("Cancel")
        self.close_button.setDefault(True)

        rows = QGridLayout()
        rows.setHorizontalSpacing(12)
        rows.setVerticalSpacing(12)
        rows.addWidget(QLabel("Status :"), 0, 0)
        rows.addWidget(self.status, 0, 1)
        rows.addWidget(QLabel("Progress :"), 1, 0)
        rows.addWidget(self.progress, 1, 1)
        rows.setColumnStretch(1, 1)
        buttons = QHBoxLayout()
        buttons.addStretch()
        buttons.addWidget(self.close_button)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 16)
        layout.setSpacing(12)
        layout.addWidget(heading)
        layout.addLayout(rows)
        layout.addSpacing(8)
        layout.addWidget(QLabel("Please note :"))
        layout.addWidget(note)
        layout.addStretch()
        layout.addLayout(buttons)

        self.close_button.clicked.connect(self._close_clicked)
        self.scanned.connect(self._show_progress)

        QTimer.singleShot(0, self, self._start_when_open)

    def _start_when_open(self) -> None:
        if self.isVisible() and not self.busy and self.examination is None:
            self.start()

    def start(self) -> None:
        self.status.setText(SEARCHING)
        self.progress.setValue(0)
        self.runner.start(
            lambda cancel: examine_c2(self.drive, cancel, progress=self.scanned.emit)
        )

    def _show_progress(self, update: ExaminationProgress) -> None:
        if update.total > 0:
            self.progress.setValue(update.scanned * 1000 // update.total)

    def _close_clicked(self) -> None:
        if self.busy:
            self.runner.cancel()
            self.close_button.setEnabled(False)
        else:
            self.accept()

    def task_finished(self, result: TaskResult) -> None:
        if result.cancelled:
            self.status.setText(CANCELLED)
        elif result.error:
            self.status.setText(result.error)
        else:
            if not isinstance(result.value, C2Examination):
                raise TypeError("Invalid C2 examination result")
            self.examination = result.value
            self.status.setText(result.value.value)
            self.progress.setValue(self.progress.maximum())
        self.status.setToolTip(self.status.text())
        self.close_button.setText("OK")
        self.close_button.setEnabled(True)
