"""Compact feature detection with measured findings and staged choices.

Technical diagnostics and overrides belong to the secondary details dialog.
"""

from collections.abc import Callable
from dataclasses import replace

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.devices.hardware.detection.model import (
    DetectionProgress,
    DriveDetection,
    DriveOptions,
    DriveRecord,
    Outcome,
)
from openaudiocopy.devices.hardware.detection.run import detect
from openaudiocopy.devices.hardware.detection.store import CapabilityStore
from openaudiocopy.devices.hardware.detection.strategy import configure
from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.ui.drive_detection import progress_text
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult

from .drive_feature_details import DriveFeatureDetailsDialog


class DriveFeaturesDialog(TaskDialog):
    phase = Signal(object)

    def __init__(
        self,
        drive: HardwareDrive,
        store: CapabilityStore,
        parent: QWidget | None = None,
        *,
        restore_speed: int | None = None,
        stage: Callable[[DriveRecord], None] | None = None,
        start: bool = False,
        vendor: bool = False,
    ) -> None:
        super().__init__(parent)
        self.drive = drive
        # Whether D8 may be tried past the lead-out.
        self.vendor = vendor
        self.store = store
        self.restore_speed = restore_speed
        # From Drive Options, Apply hands the result to the open sheet, which
        # saves it with OK, as EAC does.
        self.stage = stage
        self.record: DriveRecord | None = None
        self.configured_drive: HardwareDrive | None = None
        # A source that guarantees its C2 pointers starts with them in use.
        declared = drive.declared_features
        self._choices = DriveOptions(use_c2=declared is not None and declared.use_c2)
        self._details: DriveFeatureDetailsDialog | None = None
        self.setWindowTitle("Detect Read Features")
        self.resize(440, 405)

        heading = QLabel("Detecting CD-ROM drive features")
        heading.setToolTip(drive.info.name)
        results = QGridLayout()
        results.setHorizontalSpacing(24)
        results.setVerticalSpacing(12)
        self.result_values: dict[str, QLabel] = {}
        for row, (key, text) in enumerate(
            (
                ("cache", "Caching:"),
                ("stream", "Accurate Stream:"),
                ("c2", "C2 Error Info:"),
                # OAC addition: EAC checks this when detecting the read offset.
                ("overread", "Overread Lead-In/Out:"),
            )
        ):
            label = QLabel(text)
            value = QLabel("Not tested")
            value.setObjectName(f"feature_{key}")
            value.setAccessibleName(text.removesuffix(":"))
            value.setFrameStyle(QFrame.Shape.Panel | QFrame.Shadow.Sunken)
            value.setMargin(5)
            value.setMinimumWidth(140)
            results.addWidget(label, row, 0)
            results.addWidget(value, row, 1)
            self.result_values[key] = value
        results.setColumnStretch(0, 1)
        results.setColumnStretch(1, 1)

        self.status = QLabel("Insert an audio CD to detect the drive's features.")
        self.status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status.setWordWrap(True)
        self.status.setMinimumHeight(self.fontMetrics().lineSpacing() * 2)
        self.activity = QProgressBar()
        self.activity.setRange(0, 0)
        self.activity.setTextVisible(False)
        self.wait_notice = QLabel("Avoid heavy computer use during detection.")
        self.wait_notice.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.wait_notice.setWordWrap(True)
        information = QLabel(
            "Accurate Stream helps keep audio reads aligned. Audio caching "
            "requires cache handling for reliable extraction.\n\n"
            "C2 Error Info shows that the drive returns C2 error pointers, not "
            "that they mark every error. Audio is read twice unless you choose "
            "to use them in Details."
        )
        information.setWordWrap(True)

        self.details_button = QPushButton("Details…")
        self.detect_button = QPushButton("Detect")
        self.apply_button = QPushButton("Apply")
        self.cancel_button = QPushButton("Cancel")
        for button in (
            self.details_button,
            self.detect_button,
            self.apply_button,
            self.cancel_button,
        ):
            button.setAutoDefault(False)
        self.apply_button.setDefault(True)
        buttons = QHBoxLayout()
        buttons.addWidget(self.details_button)
        buttons.addWidget(self.detect_button)
        buttons.addStretch()
        buttons.addWidget(self.apply_button)
        buttons.addWidget(self.cancel_button)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 16)
        layout.setSpacing(12)
        layout.addWidget(heading)
        layout.addSpacing(8)
        layout.addLayout(results)
        layout.addSpacing(4)
        layout.addWidget(self.status)
        layout.addWidget(self.activity)
        layout.addWidget(self.wait_notice)
        layout.addSpacing(6)
        layout.addWidget(QLabel("Information:"))
        layout.addWidget(information)
        layout.addStretch()
        layout.addLayout(buttons)

        self.detect_button.clicked.connect(self.start_detection)
        self.details_button.clicked.connect(self.show_details)
        self.apply_button.clicked.connect(self.save)
        self.cancel_button.clicked.connect(self.reject)
        self.phase.connect(self._phase_changed)

        try:
            self.record = store.load(drive.identity)
        except OSError, ValueError:
            self.status.setText("Saved results could not be read. Run detection again.")
        if self.record is not None:
            self._choices = self.record.options
            self.status.setText("Previously detected drive features.")
            self.wait_notice.setText("Choose Apply to use these results.")
        self._show_results()
        if start:
            # As in EAC, opening the window starts detecting, unless it was
            # closed first.
            QTimer.singleShot(0, self, self._start_when_open)
        self._controls()

    def _controls(self) -> None:
        self.activity.setVisible(self.busy)
        self.detect_button.setEnabled(not self.busy)
        self.details_button.setEnabled(not self.busy and self.record is not None)
        self.apply_button.setEnabled(
            not self.busy
            and self.record is not None
            and self.drive.identity is not None
        )

    def _show_results(self) -> None:
        if self.record is None:
            return
        result = self.record.detection
        for key, finding in (
            ("cache", result.cache.caching),
            ("stream", result.accurate_stream),
            ("c2", result.c2_support),
            ("overread", result.overread),
        ):
            value = self.result_values[key]
            if finding is None:
                value.setText("Not tested")
                value.setToolTip("Run detection again to test it.")
                continue
            value.setText(
                {
                    Outcome.YES: "Yes",
                    Outcome.NO: "No",
                    Outcome.INCONCLUSIVE: "Inconclusive",
                }[finding.outcome]
            )
            value.setToolTip(finding.reason)

    def _phase_changed(self, update: DetectionProgress) -> None:
        if self.busy and not self._closing:
            self.status.setText(progress_text(update))

    def show_details(self) -> DriveFeatureDetailsDialog | None:
        if self.busy or self.record is None:
            return None
        if self._details is not None:
            self._details.raise_()
            return self._details
        dialog = DriveFeatureDetailsDialog(
            self.drive, replace(self.record, options=self._choices), self
        )
        self._details = dialog
        dialog.accepted.connect(self._accept_details)
        dialog.finished.connect(self._details_closed)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.open()
        return dialog

    def _accept_details(self) -> None:
        assert self._details is not None
        self._choices = self._details.options()
        self.wait_notice.setText("Choose Apply to use your drive settings.")

    def _details_closed(self) -> None:
        self._details = None

    def _start_when_open(self) -> None:
        if self.isVisible():
            self.start_detection()

    def start_detection(self) -> None:
        if self.busy:
            return
        for value in self.result_values.values():
            value.setText("Testing…")
            value.setToolTip("")
        self.status.setText("Please wait! Detection may take a few minutes.")
        self.wait_notice.setText("Avoid heavy computer use during detection.")
        self.runner.start(
            lambda cancel: detect(
                self.drive,
                cancel,
                progress=self.phase.emit,
                restore_speed=self.restore_speed,
                vendor=self.vendor,
            )
        )
        self._controls()

    def task_finished(self, result: TaskResult) -> None:
        if result.error or result.cancelled:
            self.status.setText(result.error or "Detection cancelled.")
            self.wait_notice.setText("Saved results have not been changed.")
            for value in self.result_values.values():
                value.setText("Not determined")
            if self.record is not None:
                self._show_results()
                self.wait_notice.setText("Previous detection results are shown above.")
        else:
            if not isinstance(result.value, DriveDetection):
                raise TypeError("Invalid drive detection result")
            self.record = DriveRecord(result.value, self._choices)
            self.status.setText("Detection finished.")
            self.wait_notice.setText("Choose Apply to use these results.")
            if self.drive.identity is None:
                self.wait_notice.setText(
                    "Drive identity is unavailable. These results cannot be saved."
                )
            self._show_results()
        self._controls()

    def save(self) -> None:
        if self.busy or self.record is None:
            return
        record = replace(self.record, options=self._choices)
        if self.stage is not None:
            self.stage(record)
            self.accept()
            return
        try:
            configured = configure(self.drive, record)
            self.store.save(record)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Could not save drive settings", str(error))
            return
        self.record = record
        self.configured_drive = configured
        self.accept()
