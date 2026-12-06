"""EAC's Analyzing window: Detect read sample offset correction."""

from collections.abc import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLayout,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.application.offsets import OffsetDetection, detect_read_offset
from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.devices.offsets.model import DriveOffset
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult

NOTE = (
    "This calculation is not exact. To get better results, you should start this "
    "detection several times in line and select the best fitting value !"
)


class OffsetDetectionDialog(TaskDialog):
    """Overread, Found CD and Sample Offset, found in one pass as in EAC.

    Apply hands the result to Drive Options, which saves it with OK. Each
    run's result is added to `runs`, which Drive Options keeps while open, so
    repeated runs can be compared, as EAC's note advises.
    """

    phase = Signal(str)

    def __init__(
        self,
        drive: HardwareDrive,
        record: DriveOffset,
        provider: AccurateRipProvider,
        mode: FetchMode,
        *,
        album: str,
        burned_with: int | None,
        typed_read: int | None = None,
        runs: list[str],
        apply: Callable[[OffsetDetection], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.runs = runs
        self.apply = apply
        self.found_offset: OffsetDetection | None = None

        self.setWindowTitle("Detect Read Sample Offset")
        self.setMinimumWidth(460)

        heading = QLabel("Detecting Overreading capability and Sample Offset")
        self.overread = QLabel("Detecting...")
        self.found = QLabel()
        self.sample_offset = QLabel()
        self.wait = QLabel("Please wait!  Calculation could take some minutes !")
        self.wait.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setMinimumWidth(420)
        note = QLabel(NOTE)
        note.setWordWrap(True)
        # OAC keeps the earlier runs of this Drive Options window in view.
        self.earlier = QLabel(", ".join(runs))
        self.earlier.setWordWrap(True)

        self.apply_button = QPushButton("Apply")
        self.apply_button.setEnabled(False)
        self.close_button = QPushButton("Cancel")
        self.close_button.setDefault(True)
        buttons = QDialogButtonBox()
        buttons.addButton(self.apply_button, QDialogButtonBox.ButtonRole.ApplyRole)
        buttons.addButton(self.close_button, QDialogButtonBox.ButtonRole.RejectRole)

        form = self.form = QFormLayout()
        form.addRow("Overread :", self.overread)
        form.addRow("Found CD :", self.found)
        form.addRow("Sample Offset :", self.sample_offset)
        # OAC's addition, for a test CD it burned with no write offset.
        # The read offset the write offset is worked out from, shown so the
        # sum is on screen.
        self.read_offset = QLabel()
        form.addRow("Read Offset :", self.read_offset)
        form.setRowVisible(self.read_offset, False)
        self.write_offset = QLabel()
        form.addRow("Write Offset :", self.write_offset)
        form.setRowVisible(self.write_offset, False)
        if runs:
            form.addRow("Earlier results :", self.earlier)
        layout = QVBoxLayout(self)
        # The window grows with its results instead of squeezing the rows.
        layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        layout.addWidget(heading)
        layout.addLayout(form)
        layout.addWidget(self.wait)
        layout.addWidget(QLabel("Information :"))
        layout.addWidget(self.status)
        layout.addWidget(note)
        layout.addWidget(buttons)

        self.phase.connect(self.status.setText)
        self.apply_button.clicked.connect(self._apply)
        self.close_button.clicked.connect(self.reject)

        self.runner.start(
            lambda cancel: detect_read_offset(
                drive,
                record,
                provider,
                cancel,
                mode,
                album=album,
                burned_with=burned_with,
                typed_read=typed_read,
                progress=self.phase.emit,
            )
        )

    def task_finished(self, result: TaskResult) -> None:
        self.wait.hide()
        self.close_button.setText("OK")
        if result.cancelled:
            self.status.setText("Detect canceled")
            return
        if result.error or not isinstance(result.value, OffsetDetection):
            self.overread.setText("")
            self.status.setText(result.error or "The detection gave no result.")
            return

        found = result.value
        self.found_offset = found
        self.overread.setText(found.overread.text)
        self.found.setText(found.found_cd)
        offset = "" if found.offset is None else f"{found.offset:+d}"
        if found.combined:
            self.sample_offset.setText(f"{offset} (combined read/write)")
        else:
            self.sample_offset.setText(offset)
        if found.write_offset is not None and found.read_offset is not None:
            value, source = found.read_offset
            self.read_offset.setText(f"{value:+d} ({source})")
            self.form.setRowVisible(self.read_offset, True)
            self.write_offset.setText(f"{found.write_offset:+d}")
            self.form.setRowVisible(self.write_offset, True)
        self.adjustSize()
        self.status.setText(found.detail)
        self.runs.append(offset or "none")
        self.apply_button.setEnabled(found.offset is not None)

    def _apply(self) -> None:
        if self.found_offset is not None and self.found_offset.offset is not None:
            self.apply(self.found_offset)
            self.apply_button.setEnabled(False)
