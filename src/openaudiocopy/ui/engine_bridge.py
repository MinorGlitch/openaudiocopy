"""The only Qt worker boundary around the synchronous extraction engine."""

from PySide6.QtCore import QObject, Qt, QThread, Signal, Slot

from openaudiocopy.application.extraction import extraction_service
from openaudiocopy.core.control import JobCancelled
from openaudiocopy.core.jobs.control import ExtractionControl
from openaudiocopy.core.jobs.model import (
    JobFailure,
    JobPhase,
    JobProgress,
    JobResult,
    TrackResult,
)
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.planning.plan import ExtractionPlan
from openaudiocopy.ui.extraction_context import ExtractionContext


class _JobThread(QThread):
    progress = Signal(object)
    prepared = Signal(object)

    def __init__(
        self,
        plan: ExtractionPlan,
        context: ExtractionContext,
        token: ExtractionControl,
        parent: QObject,
        resume_id: str | None = None,
    ) -> None:
        super().__init__(parent)

        self.result: JobResult | None = None
        self.plan, self.context, self.token = plan, context, token
        self.resume_id = resume_id

    def run(self) -> None:
        try:
            self._run()
        except Exception as error:
            self.result = JobResult(
                job_id=self.plan.job_id,
                phase=JobPhase.CANCELLED
                if isinstance(error, JobCancelled)
                else JobPhase.FAILED,
                virtual_source=self.plan.drive.virtual,
                tracks=tuple(
                    TrackResult(t.source.number, t.title) for t in self.plan.tracks
                ),
                directory=None,
                failure=JobFailure("extraction", str(error)),
            )

    def _run(self) -> None:
        with extraction_service(self.plan, self.context.tasks) as tasks:
            if self.resume_id is not None:
                self.result = tasks.resume(
                    self.resume_id,
                    self.context.drive,
                    self.token,
                    self.progress.emit,
                    self.context.accuraterip,
                    self.context.mode,
                    self.context.ctdb,
                    self.context.records,
                    quality=self.plan.settings.secure.quality,
                )
                self.prepared.emit(tasks.store.load(self.resume_id).plan)
            else:
                if self.context.drive is None:
                    raise ValueError("Insert a disc before starting extraction")
                self.result = tasks.start(
                    self.plan,
                    self.context.drive,
                    self.token,
                    self.progress.emit,
                    self.context.accuraterip,
                    self.context.mode,
                    self.context.ctdb,
                    self.context.records,
                    prepared=self.prepared.emit,
                )


class EngineBridge(QObject):
    progress = Signal(object)
    prepared = Signal(object)
    completed = Signal(object)
    activity_changed = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._worker: _JobThread | None = None
        self._cancel: ExtractionControl | None = None
        self._drive_finished = False

    @property
    def reading(self) -> bool:
        return self._worker is not None and not self._drive_finished

    @property
    def busy(self) -> bool:
        return self._worker is not None

    def start(
        self,
        plan: ExtractionPlan,
        context: ExtractionContext,
        *,
        resume_id: str | None = None,
    ) -> None:
        if self.busy:
            raise RuntimeError("An extraction is already running")

        self._drive_finished = False
        self._cancel = ExtractionControl()
        self._worker = _JobThread(
            plan,
            context,
            self._cancel,
            self,
            resume_id,
        )
        self._worker.progress.connect(
            self._forward_progress, Qt.ConnectionType.QueuedConnection
        )
        self._worker.prepared.connect(
            self.prepared.emit, Qt.ConnectionType.QueuedConnection
        )
        self._worker.finished.connect(
            self._finished, Qt.ConnectionType.QueuedConnection
        )
        self.activity_changed.emit()
        self._worker.start()

    def skip_track(self, number: int, kind: ReadPass) -> bool:
        if self._cancel is None:
            return False
        return self._cancel.skip_track((number, kind))

    def cancel(self) -> None:
        if self._cancel is not None:
            self._cancel.cancel()

    @Slot(object)
    def _forward_progress(self, event: JobProgress) -> None:
        # ENCODING is emitted only after the extraction session context closes.
        if event.phase == JobPhase.ENCODING and not self._drive_finished:
            self._drive_finished = True
            self.activity_changed.emit()
        self.progress.emit(event)

    @Slot()
    def _finished(self) -> None:
        worker = self._worker

        assert worker is not None and worker.result is not None

        result = worker.result
        self._worker = None
        self._cancel = None
        worker.deleteLater()
        # Completion reaches the UI only after the worker has actually stopped.
        self.completed.emit(result)
        self.activity_changed.emit()
