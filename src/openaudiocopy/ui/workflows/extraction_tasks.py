"""Saved extraction choices; all validation and file work stays in workers."""

from dataclasses import replace

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDialogButtonBox,
    QLabel,
    QListWidget,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.application.extraction_tasks.model import ExtractionTask
from openaudiocopy.application.extraction_tasks.service import ExtractionTasks
from openaudiocopy.application.recovery.retry import retry_qualities
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.recovery import RecoveryQuality
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult


class ExtractionTasksDialog(TaskDialog):
    resume_requested = Signal(object, object)
    results_requested = Signal(object)

    def __init__(self, tasks: ExtractionTasks, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.tasks = tasks
        self.items: tuple[ExtractionTask, ...] = ()
        self.setWindowTitle("Saved Extractions")
        self.resize(640, 340)
        self.list = QListWidget()
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.resume = QPushButton("Resume")
        self.discard = QPushButton("Discard working files")
        self.results = QPushButton("View results")
        self.quality = QComboBox()
        self.quality.setAccessibleName("Recovery quality")
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.addButton(self.resume, QDialogButtonBox.ButtonRole.ActionRole)
        buttons.addButton(self.discard, QDialogButtonBox.ButtonRole.ActionRole)
        buttons.addButton(self.results, QDialogButtonBox.ButtonRole.ActionRole)
        layout = QVBoxLayout(self)
        layout.addWidget(self.list, 1)
        layout.addWidget(self.status)
        layout.addWidget(self.quality)
        layout.addWidget(buttons)

        self.list.currentRowChanged.connect(self._selection)
        self.resume.clicked.connect(self._resume)
        self.discard.clicked.connect(self._discard)
        self.results.clicked.connect(self._results)
        buttons.rejected.connect(self.reject)
        self._load()

    def _load(self) -> None:
        self.resume.setEnabled(False)
        self.discard.setEnabled(False)
        self.results.setEnabled(False)

        def load(
            cancel: CancellationToken,
        ) -> tuple[tuple[ExtractionTask, int | None], ...]:
            self.tasks.reconcile(cancel)
            rows: list[tuple[ExtractionTask, int | None]] = []
            for item in self.tasks.store.pending():
                cancel.check()
                try:
                    size = self.tasks.retained_bytes(item)
                except (OSError, ValueError) as error:
                    rows.append((replace(item, error=str(error)), None))
                else:
                    rows.append((item, size))
            return tuple(rows)

        self.runner.start(load)

    def task_finished(self, result: TaskResult) -> None:
        if result.error:
            self._selection()
            self.status.setText(result.error)
            return
        if result.value is None:
            self._load()
            return
        rows = result.value
        assert isinstance(rows, tuple)
        self.items = tuple(item for item, _size in rows)
        self.list.clear()
        for item, size in rows:
            title = item.plan.album.title or "Untitled disc"
            usage = (
                "Folder unavailable" if size is None else f"{size / 1048576:.1f} MiB"
            )
            self.list.addItem(f"{title} — {item.status.value} — {usage}")
        self.status.setText("" if rows else "No unfinished extractions")
        if rows:
            self.list.setCurrentRow(0)
        self._selection()

    def _selection(self) -> None:
        selected = 0 <= self.list.currentRow() < len(self.items)
        self.resume.setEnabled(selected and not self.busy)
        self.discard.setEnabled(selected and not self.busy)
        self.results.setEnabled(
            selected
            and not self.busy
            and self.items[self.list.currentRow()].result is not None
        )
        if selected:
            item = self.items[self.list.currentRow()]
            self.status.setText(item.error or str(item.plan.output_directory))
            self.quality.clear()
            result = item.current or item.result
            choices = (
                retry_qualities(item.plan, result)
                if result is not None
                else (item.plan.settings.secure.quality,)
            )
            for quality in choices:
                self.quality.addItem(quality.value.title(), quality)
            self.resume.setEnabled(bool(choices) and not self.busy)
            self.quality.setEnabled(not self.busy)

    def _resume(self) -> None:
        if self.busy:
            return
        task = self.items[self.list.currentRow()]
        quality = RecoveryQuality(self.quality.currentData())
        self.accept()
        self.resume_requested.emit(task, quality)

    def _results(self) -> None:
        if not self.busy:
            task = self.items[self.list.currentRow()]
            self.accept()
            self.results_requested.emit(task)

    def _discard(self) -> None:
        if self.busy:
            return
        identifier = self.items[self.list.currentRow()].identifier
        self.resume.setEnabled(False)
        self.discard.setEnabled(False)
        self.results.setEnabled(False)
        self.quality.setEnabled(False)
        self.runner.start(lambda cancel: self.tasks.discard(identifier, cancel))
