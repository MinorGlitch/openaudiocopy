"""A cancellable Qt boundary for file work; services remain Qt-independent."""

from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import QMetaObject, QObject, Qt, Signal, Slot
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QDialog, QWidget

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.ui.worker_thread import WorkerThread


@dataclass(frozen=True, slots=True)
class TaskResult:
    value: object = None
    error: str = ""
    error_type: type[Exception] | None = None
    cancelled: bool = False


class _Thread(WorkerThread):
    def __init__(self, operation: Callable[[CancellationToken], object]) -> None:
        super().__init__()

        self.operation = operation
        self.token = CancellationToken()
        self.result = TaskResult()

    def run(self) -> None:
        try:
            self.result = TaskResult(self.operation(self.token))
        except JobCancelled:
            self.result = TaskResult(cancelled=True)
        except Exception as error:
            self.result = TaskResult(error=str(error), error_type=type(error))


class TaskRunner(QObject):
    completed = Signal(object)

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)

        self._thread: _Thread | None = None
        self._cancel_on_delete: QMetaObject.Connection | None = None

    @property
    def busy(self) -> bool:
        return self._thread is not None

    def start(self, operation: Callable[[CancellationToken], object]) -> None:
        if self.busy:
            raise RuntimeError("A file operation is already running")

        self._thread = _Thread(operation)
        self._thread.finished.connect(
            self._finished, Qt.ConnectionType.QueuedConnection
        )
        # A runner deleted with its owner cancels the work it started.
        self._cancel_on_delete = self.destroyed.connect(self._thread.token.cancel)
        self._thread.start()

    def cancel(self) -> None:
        if self._thread is not None:
            self._thread.token.cancel()

    @Slot()
    def _finished(self) -> None:
        thread = self._thread

        assert thread is not None

        self._thread = None
        if self._cancel_on_delete is not None:
            QObject.disconnect(self._cancel_on_delete)
            self._cancel_on_delete = None
        result = thread.result
        thread.result = TaskResult()
        thread.operation = lambda _token: None
        self.completed.emit(result)


class TaskDialog(QDialog):
    """Closing waits for cancellation and worker cleanup before deleting Qt objects."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)

        self.runner = TaskRunner(self)
        self._closing = False
        self.committing = False
        self.runner.completed.connect(self._task_finished)

    @property
    def busy(self) -> bool:
        return self.runner.busy

    def reject(self) -> None:
        if self.busy:
            self._closing = True
            self.runner.cancel()
        else:
            super().reject()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.busy:
            self.reject()
            event.ignore()
        else:
            super().closeEvent(event)

    def _task_finished(self, result: TaskResult) -> None:
        if self._closing and (not self.committing or result.error or result.cancelled):
            super().reject()
        else:
            self.task_finished(result)

    def task_finished(self, result: TaskResult) -> None:
        raise NotImplementedError
