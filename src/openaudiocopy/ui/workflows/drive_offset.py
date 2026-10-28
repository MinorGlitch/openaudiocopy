"""Per-drive lookup, calibration and explicit manual correction."""

from dataclasses import replace

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.application.offsets import (
    OffsetUpdate,
    calibrate_offset,
    lookup_offset,
)
from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.devices.offsets.model import DriveOffset, OffsetOrigin
from openaudiocopy.devices.offsets.store import OffsetStore
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult


class DriveOffsetDialog(TaskDialog):
    phase = Signal(str)

    def __init__(
        self,
        drive: HardwareDrive,
        store: OffsetStore,
        provider: AccurateRipProvider,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.drive, self.store, self.provider = drive, store, provider
        self.record = (
            DriveOffset(drive.identity) if drive.identity is not None else None
        )
        self.setWindowTitle("Configure AccurateRip")
        self.resize(620, 360)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.status = QLabel(
            "Look up the published correction or calibrate using this CD."
        )
        self.status.setWordWrap(True)
        self.offline = QCheckBox("Use cached data only (offline)")
        self.lookup_button = QPushButton("Look up drive offset")
        self.calibrate_button = QPushButton("Calibrate using this CD")
        self.manual = QSpinBox()
        self.manual.setRange(-999999, 999999)
        self.manual_button = QPushButton("Use manual correction")
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel
        )
        manual_row = QHBoxLayout()
        manual_row.addWidget(QLabel("Stereo sample frames"))
        manual_row.addWidget(self.manual)
        manual_row.addWidget(self.manual_button)
        actions = QHBoxLayout()
        actions.addWidget(self.lookup_button)
        actions.addWidget(self.calibrate_button)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(drive.info.name))
        layout.addWidget(self.summary)
        layout.addWidget(self.status)
        layout.addWidget(self.offline)
        layout.addLayout(actions)
        layout.addLayout(manual_row)
        layout.addWidget(self.buttons)

        self.lookup_button.clicked.connect(self.lookup)
        self.calibrate_button.clicked.connect(self.calibrate)
        self.manual_button.clicked.connect(self.use_manual)
        self.buttons.accepted.connect(self.save)
        self.buttons.rejected.connect(self.reject)
        self.phase.connect(self.status.setText)
        try:
            self.record = store.load(drive.identity) or self.record
        except (ValueError, OSError) as error:
            self.status.setText(f"Saved offset unavailable: {error}")
        if self.record is not None and self.record.frames is not None:
            self.manual.setValue(self.record.frames)
        self._refresh()

    def _refresh(self) -> None:
        usable = self.record is not None and not self.busy
        for control in (
            self.lookup_button,
            self.calibrate_button,
            self.manual_button,
            self.manual,
            self.offline,
        ):
            control.setEnabled(usable)
        self.buttons.button(QDialogButtonBox.StandardButton.Save).setEnabled(
            usable
            and self.record is not None
            and (self.record.frames is not None or bool(self.record.evidence))
        )
        if self.record is None:
            self.summary.setText(
                "Complete drive and firmware identity is required to assign an offset."
            )
        else:
            self.summary.setText(self.record.description)

    def _mode(self) -> FetchMode:
        return FetchMode.OFFLINE if self.offline.isChecked() else FetchMode.ONLINE

    def lookup(self) -> None:
        if self.busy or self.record is None:
            return
        record = self.record
        mode = FetchMode.OFFLINE if self.offline.isChecked() else FetchMode.REFRESH
        self.status.setText("Looking up published drive offset…")
        self.runner.start(
            lambda cancel: lookup_offset(record, self.provider, cancel, mode)
        )
        self._refresh()

    def calibrate(self) -> None:
        if self.busy or self.record is None:
            return
        record, mode = self.record, self._mode()
        self.status.setText("Retrieving calibration records…")
        self.runner.start(
            lambda cancel: calibrate_offset(
                self.drive,
                record,
                self.provider,
                cancel,
                mode,
                self.phase.emit,
            )
        )
        self._refresh()

    def use_manual(self) -> None:
        if self.busy or self.record is None:
            return
        self.record = replace(
            self.record,
            frames=self.manual.value(),
            origin=OffsetOrigin.MANUAL,
            evidence=(),
        )
        self.status.setText(
            "Manual correction selected. Save to apply it to this drive."
        )
        self._refresh()

    def task_finished(self, result: TaskResult) -> None:
        if result.error or result.cancelled:
            self.status.setText(
                result.error or "Cancelled; saved correction unchanged."
            )
        else:
            if not isinstance(result.value, OffsetUpdate):
                raise TypeError("Invalid offset operation result")
            self.record = result.value.record
            self.status.setText(result.value.detail + " Save to retain these results.")
        self._refresh()

    def save(self) -> None:
        if self.busy or self.record is None:
            return
        try:
            self.store.save(self.record)
        except (ValueError, OSError) as error:
            self.status.setText(f"Could not save offset: {error}")
            return
        self.accept()
