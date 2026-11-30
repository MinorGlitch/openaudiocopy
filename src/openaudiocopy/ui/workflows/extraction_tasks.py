"""Saved extraction choices; all validation and file work stays in workers."""

from dataclasses import replace

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QDialogButtonBox,
    QLabel,
    QListWidget,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.application.extraction_tasks.model import (
    ExtractionTask,
    TaskStatus,
    UnreadableExtraction,
)
from openaudiocopy.application.extraction_tasks.service import ExtractionTasks
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult

SavedExtraction = ExtractionTask | UnreadableExtraction


def _state_text(task: SavedExtraction) -> str:
    if isinstance(task, UnreadableExtraction):
        return "Saved by another version"
    if task.status == TaskStatus.STOPPED and task.encoding_pending:
        return "Encoding unfinished"
    return task.status.value


def _title(task: SavedExtraction) -> str:
    if isinstance(task, UnreadableExtraction):
        return task.title or "Untitled disc"
    return task.plan.album.title or "Untitled disc"


class ExtractionTasksDialog(TaskDialog):
    resume_requested = Signal(object)
    results_requested = Signal(object)

    def __init__(self, tasks: ExtractionTasks, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.tasks = tasks
        self.items: tuple[SavedExtraction, ...] = ()
        self.setWindowTitle("Saved Extractions")
        self.resize(640, 340)

        self.list = QListWidget()
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.resume = QPushButton("Resume")
        self.keep = QPushButton("Keep finished files")
        self.keep.setToolTip(
            "Move the files that were written and checked to the album folder "
            "and give up the encoding that is left"
        )
        self.discard = QPushButton("Discard working files")
        self.results = QPushButton("View results")
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.addButton(self.resume, QDialogButtonBox.ButtonRole.ActionRole)
        buttons.addButton(self.keep, QDialogButtonBox.ButtonRole.ActionRole)
        buttons.addButton(self.discard, QDialogButtonBox.ButtonRole.ActionRole)
        buttons.addButton(self.results, QDialogButtonBox.ButtonRole.ActionRole)

        layout = QVBoxLayout(self)
        layout.addWidget(self.list, 1)
        layout.addWidget(self.status)
        layout.addWidget(buttons)

        self.list.currentRowChanged.connect(self._selection)
        self.resume.clicked.connect(self._resume)
        self.keep.clicked.connect(self._keep)
        self.discard.clicked.connect(self._discard)
        self.results.clicked.connect(self._results)
        buttons.rejected.connect(self.reject)

        self._load()

    def _load(self) -> None:
        self.resume.setEnabled(False)
        self.keep.setEnabled(False)
        self.discard.setEnabled(False)
        self.results.setEnabled(False)

        def load(
            cancel: CancellationToken,
        ) -> tuple[tuple[SavedExtraction, int | None], ...]:
            self.tasks.reconcile(cancel)
            rows: list[tuple[SavedExtraction, int | None]] = []
            for item in self.tasks.store.pending():
                cancel.check()
                try:
                    size = self.tasks.retained_bytes(item)
                except (OSError, ValueError) as error:
                    rows.append((replace(item, error=str(error)), None))
                else:
                    rows.append((item, size))

            for entry in self.tasks.store.unreadable():
                cancel.check()
                try:
                    rows.append((entry, self.tasks.retained_bytes(entry)))
                except OSError, ValueError:
                    rows.append((entry, None))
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
            usage = (
                "Folder unavailable" if size is None else f"{size / 1048576:.1f} MiB"
            )
            self.list.addItem(f"{_title(item)} — {_state_text(item)} — {usage}")

        self.status.setText("" if rows else "No unfinished extractions")
        if rows:
            self.list.setCurrentRow(0)
        self._selection()

    def _selection(self) -> None:
        selected = 0 <= self.list.currentRow() < len(self.items)
        self.discard.setEnabled(selected and not self.busy)
        if not selected:
            self.resume.setEnabled(False)
            self.keep.setEnabled(False)
            self.results.setEnabled(False)
            return

        item = self.items[self.list.currentRow()]
        if isinstance(item, UnreadableExtraction):
            self.resume.setEnabled(False)
            self.keep.setEnabled(False)
            self.results.setEnabled(False)
            self.status.setText(
                "This version of OpenAudioCopy cannot read this saved extraction "
                f"of {item.saved.astimezone():%d %B %Y}, so it cannot be resumed "
                "or viewed. Discarding removes its working files; files already "
                f"in the output folder stay.\n{item.working}"
            )
            return

        self.resume.setEnabled(item.can_finish and not self.busy)
        self.keep.setEnabled(item.awaits_encoding and not self.busy)
        self.results.setEnabled(item.result is not None and not self.busy)
        if item.error:
            self.status.setText(item.error)
        elif item.awaits_encoding:
            self.status.setText(
                "The audio was read, but encoding did not finish. Nothing is in "
                "the album folder yet. Resume to finish encoding, or keep the "
                f"files that are finished.\n{item.plan.output_directory}"
            )
        elif item.can_finish:
            self.status.setText(str(item.plan.output_directory))
        else:
            self.status.setText(
                "This extraction stopped before it was complete and cannot be "
                "continued. Extract the disc again to get the missing audio; "
                "these working files are no longer needed.\n"
                f"{item.plan.output_directory}"
            )

    def _resume(self) -> None:
        if self.busy:
            return
        task = self.items[self.list.currentRow()]
        self.accept()
        self.resume_requested.emit(task)

    def _keep(self) -> None:
        if self.busy:
            return
        item = self.items[self.list.currentRow()]
        self.resume.setEnabled(False)
        self.keep.setEnabled(False)
        self.discard.setEnabled(False)
        self.results.setEnabled(False)

        def keep(cancel: CancellationToken) -> None:
            self.tasks.keep(item.identifier, cancel, lambda _progress: None)

        self.runner.start(keep)

    def _results(self) -> None:
        if not self.busy:
            task = self.items[self.list.currentRow()]
            self.accept()
            self.results_requested.emit(task)

    def _discard(self) -> None:
        if self.busy:
            return
        item = self.items[self.list.currentRow()]
        discard = self.tasks.discard
        if isinstance(item, UnreadableExtraction):
            discard = self.tasks.discard_unreadable
        self.resume.setEnabled(False)
        self.keep.setEnabled(False)
        self.discard.setEnabled(False)
        self.results.setEnabled(False)
        self.runner.start(lambda _cancel: discard(item.identifier))
