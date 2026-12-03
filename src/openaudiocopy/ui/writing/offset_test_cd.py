"""Drive Options → Writer → Create Offset Test CD, as in EAC.

The button writes EAC's offset test CD on the drive whose options are open,
with the write offset typed beside it, and shows only EAC's small "CD Write"
progress window.
"""

from collections.abc import Callable

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QMessageBox, QWidget

from openaudiocopy.application.writing.calibration import write_offset_test_cd
from openaudiocopy.application.writing.progress import ProgressThrottle
from openaudiocopy.application.writing.service import WritingService
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.writing.devices import (
    WriteCompletionAction,
    WriteOptions,
    WriteProgress,
)
from openaudiocopy.ui.task_runner import TaskResult, TaskRunner

from .dialogs import WriteProgressDialog

TITLE = "CD Write"


class OffsetTestCdWriter(QObject):
    """One test CD burn; `finished` is emitted when the window has closed."""

    progressed = Signal(object)
    finished = Signal()

    def __init__(
        self,
        service: WritingService,
        recorder: str,
        write_offset: int,
        completion: WriteCompletionAction,
        parent: QWidget,
    ) -> None:
        super().__init__(parent)
        self.parent_widget = parent
        self.runner = TaskRunner(self)
        self.progress = WriteProgressDialog(parent)
        self.progress.set_compact(True)

        self.progressed.connect(self._progress)
        self.progress.cancel_requested.connect(self.runner.cancel)
        self.runner.completed.connect(self._completed)

        throttle = ProgressThrottle(self.progressed.emit)
        options = WriteOptions(
            verify=False,
            write_offset=write_offset,
            cd_text=False,
            codes=False,
            completion=completion,
        )

        def write(token: CancellationToken) -> None:
            chosen = next(
                (
                    item
                    for item in service.discover(token)
                    if item.identifier == recorder
                ),
                None,
            )
            if chosen is None:
                raise ValueError("The recorder of this drive was not found")
            media = service.inspect(chosen, token)
            if not media.blank:
                raise ValueError("Insert an empty CD-R or CD-RW in this drive")
            write_offset_test_cd(service, media, options, token, throttle)

        self.operation: Callable[[CancellationToken], None] = write

    def start(self) -> None:
        self.progress.begin(TITLE)
        self.runner.start(self.operation)

    def _progress(self, value: object) -> None:
        if isinstance(value, WriteProgress):
            self.progress.update_progress(value)

    def _completed(self, result: TaskResult) -> None:
        success = not result.error and not result.cancelled
        self.progress.finish(result.error or "Finished", success=success)
        if result.error:
            QMessageBox.warning(self.parent_widget, TITLE, result.error)
        elif success:
            QMessageBox.information(
                self.parent_widget, TITLE, "The offset test CD has been written."
            )
        self.finished.emit()
