"""File selection and destination review for the shared conversion service."""

import time
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QLabel,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.application.conversion.job import run_conversion
from openaudiocopy.application.conversion.model import (
    WAVE_OUTPUT,
    ConversionOptions,
    ConversionPlan,
    ConversionProgress,
    ConversionResult,
)
from openaudiocopy.application.conversion.prepare import prepare_conversion
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.preferences import Preferences
from openaudiocopy.preferences.naming import naming_settings
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult

if TYPE_CHECKING:
    from openaudiocopy.ui.controller import WindowController


class ConvertAudioDialog(TaskDialog):
    progressed = Signal(object)

    def __init__(
        self,
        paths: tuple[Path, ...],
        destination: Path,
        settings: Preferences,
        queue: EncodingQueue,
        parent: QWidget | None = None,
        *,
        decompress: bool = False,
    ) -> None:
        super().__init__(parent)
        self.paths, self.destination = paths, destination
        self.settings, self.queue, self.decompress = settings, queue, decompress
        self.plan: ConversionPlan | None = None
        self.conversion_result: ConversionResult | None = None
        self._started = False
        self._dismissed = False
        self._last_notification = 0.0
        self.setWindowTitle(
            "Decompress Audio Files" if decompress else "Compress Audio Files"
        )
        self.resize(760, 470)

        self.output = QComboBox()
        if decompress:
            self.output.addItem("WAV", (WAVE_OUTPUT,))
        else:
            presets = tuple(p for p in settings.output_presets if p.enabled)
            self.output.addItem("All enabled output presets", presets)
            for preset in presets:
                self.output.addItem(preset.name, (preset,))
        self.output.setEnabled(not decompress)
        self.use_naming = QCheckBox("Use the naming scheme from OAC Options")
        self.location = QLabel(str(destination))
        self.location.setWordWrap(True)
        self.browse = QPushButton("Change folder…")
        self.files = QTreeWidget()
        self.files.setHeaderLabels(("Input", "Output", "Status"))
        self.files.setRootIsDecorated(False)
        self.status = QLabel("Checking input files…")
        self.status.setWordWrap(True)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.warnings = QPlainTextEdit()
        self.warnings.setReadOnly(True)
        self.warnings.setMaximumHeight(96)
        self.warnings.hide()

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.start_button = buttons.addButton(
            "Convert", QDialogButtonBox.ButtonRole.ActionRole
        )
        self.start_button.setEnabled(False)
        self.close_button = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        form = QFormLayout()
        form.addRow("Output", self.output)
        form.addRow("Output folder", self.location)
        form.addRow("", self.browse)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.use_naming)
        layout.addWidget(self.files, 1)
        layout.addWidget(self.warnings)
        layout.addWidget(self.status)
        layout.addWidget(self.progress)
        layout.addWidget(buttons)

        self.start_button.clicked.connect(self.start_conversion)
        buttons.rejected.connect(self.reject)
        self.browse.clicked.connect(self.choose_folder)
        self.use_naming.toggled.connect(self.prepare)
        self.output.currentIndexChanged.connect(self.prepare)
        self.progressed.connect(self.update_progress)
        QTimer.singleShot(0, self.prepare)

    def done(self, result: int) -> None:
        if self.busy:
            self.reject()
            return
        self._dismissed = True
        super().done(result)

    def _controls(self, enabled: bool) -> None:
        self.output.setEnabled(enabled and not self.decompress)
        self.use_naming.setEnabled(enabled)
        self.browse.setEnabled(enabled)
        self.start_button.setEnabled(enabled and self.plan is not None)

    def choose_folder(self) -> None:
        directory = QFileDialog.getExistingDirectory(
            self, "Choose output folder", str(self.destination)
        )
        if directory and not self._closing and not self._dismissed:
            self.destination = Path(directory)
            self.prepare()

    def _notify(self, event: ConversionProgress) -> None:
        now = time.monotonic()
        if now - self._last_notification >= 0.05 or event.done == event.total:
            self._last_notification = now
            self.progressed.emit(event)

    def prepare(self) -> None:
        if self.busy or self._closing or self._dismissed or self._started:
            return
        self.plan = None
        self.files.clear()
        self.warnings.clear()
        self.warnings.hide()
        self._controls(False)
        try:
            options = ConversionOptions(
                presets=tuple(self.output.currentData()),
                naming=naming_settings(self.settings.snapshot)
                if self.use_naming.isChecked()
                else None,
                private_report_paths=bool(
                    self.settings.get("tools/private_report_paths")
                ),
            )
        except ValueError as error:
            self.status.setText(str(error))
            self._controls(True)
            return
        self.runner.start(
            lambda cancel: prepare_conversion(
                self.paths,
                self.destination,
                options,
                cancel,
                self._notify,
            )
        )

    def start_conversion(self) -> None:
        if self.plan is None or self.busy or self._closing or self._started:
            return
        plan = self.plan
        self._started = True
        self._controls(False)
        self.runner.start(
            lambda cancel: run_conversion(plan, self.queue, cancel, self._notify)
        )

    def update_progress(self, event: ConversionProgress) -> None:
        self.status.setText(
            event.stage + (f": {event.filename}" if event.filename else "")
        )
        self.progress.setRange(0, max(0, event.total))
        self.progress.setValue(event.done)

    def task_finished(self, result: TaskResult) -> None:
        if isinstance(result.value, ConversionPlan):
            self.plan = result.value
            for request in self.plan.requests:
                QTreeWidgetItem(
                    self.files,
                    (
                        request.artifact.path.name,
                        str(request.destination.relative_to(self.plan.directory)),
                        "Ready",
                    ),
                )
            self.files.resizeColumnToContents(0)
            self.files.resizeColumnToContents(1)
            self.location.setText(str(self.plan.directory))
            self.warnings.setPlainText("\n".join(self.plan.warnings))
            self.warnings.setVisible(bool(self.plan.warnings))
            self.status.setText("Ready to convert.")
            self.progress.setRange(0, 1)
            self.progress.setValue(0)
            self._controls(True)
            return
        if isinstance(result.value, ConversionResult):
            self.conversion_result = result.value
            self.status.setText(
                result.value.status
                + (": " + result.value.error if result.value.error else "")
            )
            self.files.clear()
            for task in result.value.tasks:
                item = QTreeWidgetItem(
                    self.files,
                    (
                        task.request.artifact.path.name,
                        task.request.destination.name,
                        task.status.value,
                    ),
                )
                item.setToolTip(2, task.error)
        else:
            self.status.setText(result.error or "Cancelled")
        self.progress.setRange(0, 1)
        self.progress.setValue(
            int(
                bool(
                    self.conversion_result
                    and self.conversion_result.status == "Completed"
                )
            )
        )
        if self._started:
            self.close_button.setText("Close")
            if self.conversion_result and self.conversion_result.status != "Completed":
                self.status.setText(
                    self.status.text()
                    + "\nResume or remove unfinished tasks in Compression Queue."
                )
        else:
            self._controls(True)


def show_conversion(controller: WindowController, *, decompress: bool = False) -> None:
    window = controller.window
    if window.closing or controller.engine.busy or window.active_dialog is not None:
        return
    filenames, _ = QFileDialog.getOpenFileNames(
        window,
        "Choose audio files",
        "",
        "Compressed audio (*.flac *.mp3)"
        if decompress
        else "Audio files (*.wav *.wave *.flac *.mp3)",
    )
    if not filenames or window.closing:
        return
    paths = tuple(Path(name) for name in filenames)
    directory = QFileDialog.getExistingDirectory(
        window, "Choose output folder", str(paths[0].parent)
    )
    if not directory or window.closing:
        return
    window.show_dialog(
        ConvertAudioDialog(
            paths,
            Path(directory),
            controller.settings,
            controller.engine.encoders,
            window,
            decompress=decompress,
        )
    )
