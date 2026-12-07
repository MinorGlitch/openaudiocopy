"""Autodetect read command: try each command on the loaded CD and show the result.

Drive Options opens this window. Apply hands the method found to the open
sheet, which shows it in the Drive read command list and saves it with OK.
"""

from collections.abc import Callable

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QDialogButtonBox,
    QHeaderView,
    QLabel,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.read_command import ReadCommand, ReadMethod
from openaudiocopy.devices.hardware.detection.read_method import (
    MethodDetection,
    detect_read_method,
)
from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult


class ReadCommandDetectionDialog(TaskDialog):
    trying = Signal(object)

    def __init__(
        self,
        drive: HardwareDrive,
        *,
        vendor: bool,
        apply: Callable[[ReadMethod], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.drive = drive
        self.vendor = vendor
        self.apply_method = apply
        self.detection: MethodDetection | None = None
        self.setWindowTitle("Autodetect read command")
        self.resize(460, 360)

        self.status = QLabel("Trying each read command on the audio CD…")
        self.status.setWordWrap(True)
        self.trials = QTreeWidget()
        self.trials.setObjectName("read_command_trials")
        self.trials.setHeaderLabels(("Read command", "Result"))
        self.trials.setRootIsDecorated(False)
        header = self.trials.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setStretchLastSection(True)
        buttons = QDialogButtonBox()
        self.apply_button = QPushButton("Apply")
        self.apply_button.setEnabled(False)
        buttons.addButton(self.apply_button, QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton(QDialogButtonBox.StandardButton.Cancel)

        layout = QVBoxLayout(self)
        layout.addWidget(self.status)
        layout.addWidget(self.trials, 1)
        layout.addWidget(buttons)

        self.trying.connect(self._trying)
        self.apply_button.clicked.connect(self._apply)
        buttons.rejected.connect(self.reject)

    def start(self) -> None:
        candidates = ReadCommand.AUTODETECT.candidates(vendor=self.vendor)
        self.runner.start(lambda cancel: self._detect(candidates, cancel))

    def _detect(
        self, candidates: tuple[ReadMethod, ...], cancel: CancellationToken
    ) -> MethodDetection:
        with self.drive.inspect(cancel) as session:
            return detect_read_method(session, candidates, cancel, self.trying.emit)

    def _trying(self, method: ReadMethod) -> None:
        if self.busy and not self._closing:
            self.status.setText(f"Trying Read command {method.label}…")

    def task_finished(self, result: TaskResult) -> None:
        if result.error or result.cancelled:
            self.status.setText(result.error or "Autodetect was cancelled.")
            return
        if not isinstance(result.value, MethodDetection):
            raise TypeError("Invalid read command detection")

        self.detection = result.value
        for trial in self.detection.trials:
            item = QTreeWidgetItem((trial.method.label, trial.result.value))
            item.setToolTip(1, trial.reason)
            self.trials.addTopLevelItem(item)
        found = self.detection.method
        if found is None:
            self.status.setText(
                "No read command returned audio. The setting stays as it is."
            )
            return
        self.status.setText(
            f"Read command {found.label} reads this drive. Choose Apply to use it."
        )
        self.apply_button.setEnabled(True)

    def _apply(self) -> None:
        if self.busy or self.detection is None or self.detection.method is None:
            return
        self.apply_method(self.detection.method)
        self.accept()
