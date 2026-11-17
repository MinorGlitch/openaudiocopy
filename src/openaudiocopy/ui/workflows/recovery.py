"""Recovery choices and progress; reading and publication stay in the application."""

from collections.abc import Callable

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from openaudiocopy.application.extraction import extraction_service
from openaudiocopy.application.extraction_records import ExtractionRecords
from openaudiocopy.application.extraction_tasks.service import ExtractionTasks
from openaudiocopy.application.recovery.retry import (
    RetryOutcome,
    retry_qualities,
)
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import AudioDrive
from openaudiocopy.core.jobs.model import JobPhase, JobProgress, JobResult
from openaudiocopy.core.jobs.outputs import encoding_ready
from openaudiocopy.core.planning.plan import ExtractionPlan
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult


class RecoveryPanel(QWidget):
    working = Signal(bool)
    completed = Signal(object)
    progress = Signal(object)
    message = Signal(str)

    def __init__(
        self,
        dialog: TaskDialog,
        plan: ExtractionPlan,
        result: JobResult,
        drive: AudioDrive | None,
        *,
        accuraterip: AccurateRipProvider | None,
        ctdb: CTDBProvider | None,
        mode: FetchMode,
        records: ExtractionRecords | None,
        handoff: Callable[[Callable[[], None]], bool] | None = None,
        tasks: ExtractionTasks | None = None,
    ) -> None:
        super().__init__(dialog)
        self.dialog, self.plan, self.result, self.drive = dialog, plan, result, drive
        self.accuraterip, self.ctdb, self.mode, self.records = (
            accuraterip,
            ctdb,
            mode,
            records,
        )
        self.running = False
        self._pending_start: object | None = None
        self.handoff = handoff
        self.tasks = tasks

        self.status = QLabel("Unfinished audio is saved for recovery.")
        self.status.setWordWrap(True)
        self.retry = QPushButton()
        self.retry.setAutoDefault(False)
        self.database = QPushButton("Try database recovery")
        self.database.setAutoDefault(False)
        self.cancel = QPushButton("Cancel recovery")
        self.cancel.setAutoDefault(False)
        self.cancel.setVisible(False)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.status)
        row = QHBoxLayout()
        row.addWidget(self.retry)
        row.addWidget(self.database)
        row.addWidget(self.cancel)
        row.addStretch()
        layout.addLayout(row)

        self.retry.clicked.connect(self.start_retry)
        self.database.clicked.connect(self.start_database_recovery)
        self.message.connect(self.status.setText)
        self.cancel.clicked.connect(self.cancel_recovery)
        self.progress.connect(self._progress)
        self._refresh()

    @property
    def waiting(self) -> bool:
        return self._pending_start is not None

    def _refresh(self) -> None:
        choices = retry_qualities(self.plan, self.result)
        busy = self.running or self.waiting
        finished = self.result.phase == JobPhase.COMPLETED or any(
            item.completed for item in self.result.database_recovery
        )
        self.retry.setVisible(not finished)
        self.database.setVisible(not finished and self.plan.operation.writes_audio)
        self.database.setEnabled(not busy and self.drive is not None)
        encoding = encoding_ready(self.plan, self.result)
        self.retry.setEnabled(bool(choices) and not busy)
        action = (
            "Continue"
            if choices and choices[0] == self.plan.settings.secure.quality
            else "Retry"
        )
        self.retry.setText(
            f"{action} with {choices[0].value.title()} recovery"
            if choices
            else "Maximum recovery setting reached"
        )
        if encoding:
            self.retry.setText("Finish encoding")
        self.cancel.setVisible(busy)

    def start_retry(self) -> None:
        if self.dialog.busy or self.running or self.waiting:
            return
        choices = retry_qualities(self.plan, self.result)
        if not choices:
            return

        def resume(cancel: CancellationToken) -> RetryOutcome:
            with extraction_service(self.plan, self.tasks) as tasks:
                result = tasks.resume(
                    self.plan.job_id,
                    self.drive,
                    cancel,
                    self.progress.emit,
                    self.accuraterip,
                    self.mode,
                    self.ctdb,
                    self.records,
                    quality=choices[0],
                )
                return RetryOutcome(tasks.store.load(self.plan.job_id).plan, result)

        self._request(resume)

    def start_database_recovery(self) -> None:
        if self.dialog.busy or self.running or self.waiting or self.drive is None:
            return

        drive = self.drive
        assert drive is not None

        def recover(cancel: CancellationToken) -> RetryOutcome:
            with extraction_service(self.plan, self.tasks) as tasks:
                result = tasks.recover(
                    self.plan.job_id,
                    drive,
                    cancel,
                    lambda event: self.message.emit(event.message),
                    accuraterip=self.accuraterip,
                    ctdb=self.ctdb,
                    mode=self.mode,
                )
                return RetryOutcome(tasks.store.load(self.plan.job_id).plan, result)

        self._request(recover)

    def _request(self, operation: Callable[[CancellationToken], object]) -> None:
        request = object()
        self._pending_start = request
        self.dialog.committing = True
        self.status.setText("Waiting for the drive…")
        self._refresh()
        self.working.emit(True)

        def begin() -> None:
            # A delayed handoff can outlive this dialog. Closing or cancelling
            # clears waiting before any Qt object or saved source is accessed.
            if self._pending_start is not request:
                return
            self._pending_start = None
            self.running = True
            self.status.setText("Checking the CD and saved audio…")
            self._refresh()
            self.dialog.runner.start(operation)

        if self.handoff is None or not self.handoff(begin):
            begin()

    def cancel_recovery(self) -> None:
        if self.waiting:
            self._pending_start = None
            self.dialog.committing = False
            self.status.setText("Recovery cancelled")
            self._refresh()
            self.working.emit(False)
        elif self.running:
            self.dialog.runner.cancel()

    def _progress(self, value: object) -> None:
        if isinstance(value, JobProgress):
            message = value.message
            if value.recovery is not None:
                message += (
                    f" · Attempt {value.recovery.attempt} of {value.recovery.limit}"
                )
            self.status.setText(message)

    def task_finished(self, task: TaskResult) -> bool:
        if not self.running:
            return False
        self.running = False
        self.dialog.committing = False
        if isinstance(task.value, RetryOutcome):
            self.plan, self.result = task.value.plan, task.value.result
            self.status.setText(
                self.result.failure.message
                if self.result.failure
                else self.result.phase.value
            )
            if self.result.database_recovery:
                recovery = self.result.database_recovery[-1]
                self.status.setText(recovery.detail)
            self.completed.emit(task.value)
        else:
            self.status.setText(task.error or "Recovery cancelled")
        self._refresh()
        self.working.emit(False)
        return True
