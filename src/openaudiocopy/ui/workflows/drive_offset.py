"""Per-drive lookup, calibration and explicit manual correction."""

from dataclasses import replace

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLayout,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.application.offsets import (
    OffsetUpdate,
    calibrate_offset,
    lookup_offset,
    measure_with_test_cd,
)
from openaudiocopy.application.writing.calibration import is_offset_test_disc
from openaudiocopy.core.offsets import OffsetCdMeaning
from openaudiocopy.devices.hardware.capabilities import HardwareIdentity
from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.devices.offsets.model import DriveOffset, OffsetOrigin
from openaudiocopy.devices.offsets.store import OffsetStore
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult


class DriveOffsetDialog(TaskDialog):
    """A drive's read offset: looked up, typed, or found from a CD.

    Looking up and typing need only the drive; calibrating and measuring read
    the audio CD in it, so they wait for one.
    """

    phase = Signal(str)

    def __init__(
        self,
        identity: HardwareIdentity | None,
        name: str,
        disc: HardwareDrive | None,
        store: OffsetStore,
        provider: AccurateRipProvider,
        parent: QWidget | None = None,
        *,
        burned_with: int | None = None,
    ) -> None:
        super().__init__(parent)
        self.drive, self.store, self.provider = disc, store, provider
        # How OAC burned this drive's offset test CD, when it did.
        self.burned_with = burned_with
        self.record = DriveOffset(identity) if identity is not None else None
        self.setWindowTitle("Configure AccurateRip")
        self.setMinimumWidth(520)

        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.published = QLabel("Not looked up")
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setMinimumWidth(460)

        self.offline = QCheckBox("Use cached data only (offline)")
        self.lookup_button = QPushButton("Look up drive offset")
        self.calibrate_button = QPushButton("Calibrate using this CD")
        self.manual = QSpinBox()
        self.manual.setRange(-999999, 999999)
        self.manual_button = QPushButton("Use manual correction")
        self.options_button = QPushButton("Options…")
        self.options_button.setCheckable(True)
        self.options_button.setAutoDefault(False)
        self.advanced = QWidget()
        self.advanced.hide()
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel
        )

        manual_row = QHBoxLayout()
        manual_row.addWidget(QLabel("Correction (samples)"))
        manual_row.addWidget(self.manual)
        manual_row.addWidget(self.manual_button)
        actions = QHBoxLayout()
        actions.addWidget(self.lookup_button)
        actions.addWidget(self.calibrate_button)

        advanced_layout = QVBoxLayout(self.advanced)
        advanced_layout.setContentsMargins(0, 8, 0, 8)
        advanced_layout.addWidget(self.offline)
        advanced_layout.addLayout(manual_row)

        form = QFormLayout()
        drive_name = QLabel(name)
        drive_name.setWordWrap(True)
        form.addRow("CD drive", drive_name)
        form.addRow("Read correction", self.summary)
        form.addRow("Published correction", self.published)

        bottom = QHBoxLayout()
        bottom.addWidget(self.options_button)
        bottom.addStretch()
        bottom.addWidget(self.buttons)

        layout = QVBoxLayout(self)
        # The window grows with its messages instead of squeezing the rows.
        layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        layout.addLayout(form)
        layout.addWidget(self.status)
        layout.addLayout(actions)
        layout.addWidget(self.advanced)
        layout.addLayout(bottom)

        self.lookup_button.clicked.connect(self.lookup)
        self.calibrate_button.clicked.connect(self.calibrate)
        self.manual_button.clicked.connect(self.use_manual)
        self.options_button.toggled.connect(self._show_options)
        self.buttons.accepted.connect(self.save)
        self.buttons.rejected.connect(self.reject)
        self.phase.connect(self.status.setText)

        try:
            if identity is not None:
                self.record = store.load(identity) or self.record
        except (ValueError, OSError) as error:
            self.status.setText(f"Saved offset unavailable: {error}")
        if self.record is not None and self.record.frames is not None:
            self.manual.setValue(self.record.frames)
        self._refresh()

    def _show_options(self, visible: bool) -> None:
        self.advanced.setVisible(visible)
        self.options_button.setText("Hide options" if visible else "Options…")
        self.adjustSize()

    def _refresh(self) -> None:
        usable = self.record is not None and not self.busy
        for control in (
            self.lookup_button,
            self.calibrate_button,
            self.manual_button,
            self.manual,
            self.offline,
            self.options_button,
        ):
            control.setEnabled(usable)
        self.calibrate_button.setEnabled(usable and self.drive is not None)
        self.calibrate_button.setToolTip(
            "" if self.drive is not None else "Insert an audio CD to calibrate with it."
        )
        self.buttons.button(QDialogButtonBox.StandardButton.Save).setEnabled(
            usable
            and self.record is not None
            and (self.record.frames is not None or bool(self.record.calibrations))
        )
        # EAC's offset test CD is measured instead of looked up.
        self.calibrate_button.setText(
            "Measure with offset test CD"
            if self.drive is not None and is_offset_test_disc(self.drive.layout)
            else "Calibrate using this CD"
        )
        if self.record is None:
            self.summary.setText("Unavailable: drive identity is incomplete")
        elif self.record.frames is None:
            self.summary.setText("Not configured")
        else:
            self.summary.setText(
                f"{self.record.frames:+d} samples ({self.record.origin.value})"
            )
        self.summary.setToolTip("" if self.record is None else self.record.description)

        correction = None if self.record is None else self.record.published_frames
        self.published.setText(
            "Not looked up" if correction is None else f"{correction:+d} samples"
        )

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
        drive = self.drive
        if self.busy or self.record is None or drive is None:
            return
        record, mode = self.record, self._mode()
        if is_offset_test_disc(drive.layout):
            self.status.setText("Searching Passage...")
            self.runner.start(
                lambda cancel: measure_with_test_cd(
                    drive, record, cancel, burned_with=self.burned_with
                )
            )
            self._refresh()
            return
        self.status.setText("Retrieving calibration records…")
        self.runner.start(
            lambda cancel: calibrate_offset(
                drive,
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
            calibrations=(),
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
            update = result.value
            self.record = update.record
            reading = update.offset_cd
            if reading is not None and reading.meaning == OffsetCdMeaning.COMBINED:
                # Nothing here changes: the read offset stays as it was.
                text = update.detail
                if reading.write is not None:
                    text += (
                        f" With the read offset here, the write offset is "
                        f"{reading.write:+d}: set it on Drive Options → Writer."
                    )
                self.status.setText(text)
            else:
                self.status.setText(f"{update.detail} Save keeps it.")
        self._refresh()
        self.adjustSize()

    def save(self) -> None:
        if self.busy or self.record is None:
            return
        try:
            self.store.save(self.record)
        except (ValueError, OSError) as error:
            self.status.setText(f"Could not save offset: {error}")
            return
        self.accept()
