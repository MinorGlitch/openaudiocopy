"""Cancellable disc-identifier preparation and ordinary CUE file saving."""

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialogButtonBox,
    QLabel,
    QProgressBar,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.application.cue_export import save_cue
from openaudiocopy.application.disc_codes import CodePreparation, prepare_disc_codes
from openaudiocopy.core.devices import AudioDrive
from openaudiocopy.core.models.output import CueSheet
from openaudiocopy.core.planning.plan import ExtractionPlan
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult


class CuePreparationDialog(TaskDialog):
    def __init__(
        self,
        plan: ExtractionPlan,
        drive: AudioDrive,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.plan, self.drive = plan, drive
        self.prepared_plan: ExtractionPlan | None = None
        self.preparation: CodePreparation | None = None
        self._started = False
        self._dismissed = False
        self.setWindowTitle("Read Disc Identifiers")
        self.setMinimumWidth(360)
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)

        self.status = QLabel("Reading catalog number and track ISRCs…")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self.continue_button = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.continue_button.setText("Continue")
        self.continue_button.hide()

        layout = QVBoxLayout(self)
        layout.addWidget(self.status)
        layout.addWidget(self.progress)
        layout.addWidget(self.buttons)

        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

    def start(self) -> None:
        if self._started or self._dismissed or self._closing:
            return
        self._started = True
        plan, drive = self.plan, self.drive
        self.runner.start(lambda cancel: prepare_disc_codes(plan, drive, cancel))

    def task_finished(self, result: TaskResult) -> None:
        if self._dismissed:
            return
        if self._closing or result.cancelled:
            self.reject()
            return

        self.progress.hide()
        if result.error or not isinstance(result.value, CodePreparation):
            detail = result.error or "Unexpected preparation result"
            self.status.setText(f"Could not read disc identifiers: {detail}")
            self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Close")
            return

        self.preparation = result.value
        self.prepared_plan = result.value.plan
        if result.value.notices:
            self.status.setText("\n".join(result.value.notices))
            self.continue_button.show()
            self.continue_button.setDefault(True)
        else:
            self.accept()

    def accept(self) -> None:
        if self.prepared_plan is None or self.busy or self._closing or self._dismissed:
            return
        super().accept()

    def reject(self) -> None:
        if self.busy:
            self.status.setText("Stopping…")
            self.buttons.setEnabled(False)
        super().reject()

    def done(self, result: int) -> None:
        self._dismissed = True
        if result != self.DialogCode.Accepted:
            self.prepared_plan = None
            self.preparation = None
        super().done(result)


class CueSaveDialog(TaskDialog):
    def __init__(
        self,
        sheet: CueSheet,
        destination: Path,
        parent: QWidget | None = None,
        *,
        overwrite: bool = False,
    ) -> None:
        super().__init__(parent)
        self.sheet, self.destination, self.overwrite = sheet, destination, overwrite
        self.committing = True
        self.setWindowTitle("Save CUE Sheet")
        self.status = QLabel(f"Saving {destination.name}…")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)

        layout = QVBoxLayout(self)
        layout.addWidget(self.status)
        layout.addWidget(self.progress)
        layout.addWidget(self.buttons)
        self.buttons.rejected.connect(self.reject)

    def start(self) -> None:
        sheet, destination, overwrite = self.sheet, self.destination, self.overwrite
        self.runner.start(
            lambda cancel: save_cue(sheet, destination, cancel, overwrite=overwrite)
        )

    def task_finished(self, result: TaskResult) -> None:
        if result.cancelled:
            self.reject()
        elif result.error:
            self.progress.hide()
            self.status.setText(f"Could not save CUE sheet: {result.error}")
            self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Close")
        else:
            self.accept()
