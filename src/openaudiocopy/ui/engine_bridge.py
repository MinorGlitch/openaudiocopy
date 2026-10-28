"""The only Qt worker boundary around the synchronous extraction engine."""

from PySide6.QtCore import QObject, Qt, QThread, QTimer, Signal, Slot

from openaudiocopy.application.extraction import extract
from openaudiocopy.application.extraction_records import ExtractionRecords
from openaudiocopy.core.devices import AudioDrive
from openaudiocopy.core.jobs.control import ExtractionControl
from openaudiocopy.core.jobs.model import JobPhase, JobProgress, JobResult
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.planning.plan import ExtractionPlan
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.resources import FetchMode


class _JobThread(QThread):
    progress = Signal(object)
    prepared = Signal(object)

    def __init__(
        self,
        plan: ExtractionPlan,
        drive: AudioDrive,
        token: ExtractionControl,
        parent: QObject,
        provider: AccurateRipProvider | None,
        mode: FetchMode,
        encoders: EncodingQueue,
        records: ExtractionRecords | None,
        ctdb_provider: CTDBProvider | None,
    ) -> None:
        super().__init__(parent)

        self.result: JobResult | None = None
        self.plan, self.drive, self.token = plan, drive, token
        self.provider, self.mode = provider, mode
        self.encoders = encoders
        self.records = records
        self.ctdb_provider = ctdb_provider

    def run(self) -> None:
        self.result = extract(
            self.plan,
            self.drive,
            self.token,
            self.progress.emit,
            self.provider,
            self.mode,
            self.encoders,
            self.records,
            self.ctdb_provider,
            prepared=self.prepared.emit,
        )


class EngineBridge(QObject):
    progress = Signal(object)
    prepared = Signal(object)
    completed = Signal(object)
    idle = Signal()

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        provider: AccurateRipProvider | None = None,
        ctdb_provider: CTDBProvider | None = None,
        encoders: EncodingQueue | None = None,
    ) -> None:
        super().__init__(parent)

        self._worker: _JobThread | None = None
        self._cancel: ExtractionControl | None = None
        self.provider = provider
        self.ctdb_provider = ctdb_provider
        self.encoders = encoders if encoders is not None else EncodingQueue()
        self._encoding_busy = False
        self._drive_finished = False
        self._timer = QTimer(self)
        self._timer.setInterval(100)
        self._timer.timeout.connect(self._check_encoding)
        self._timer.start()

    @property
    def reading(self) -> bool:
        return self._worker is not None and not self._drive_finished

    @property
    def busy(self) -> bool:
        return self._worker is not None or self.encoders.busy

    def _check_encoding(self) -> None:
        active = self.encoders.busy
        if self._encoding_busy and not active and self._worker is None:
            self.idle.emit()
        self._encoding_busy = active

    def start(
        self,
        plan: ExtractionPlan,
        drive: AudioDrive,
        *,
        online: bool = False,
        records: ExtractionRecords | None = None,
    ) -> None:
        if self.busy:
            raise RuntimeError("An extraction is already running")

        self._drive_finished = False
        self._cancel = ExtractionControl()
        self.encoders.configure(plan.encoding_workers)
        self._worker = _JobThread(
            plan,
            drive,
            self._cancel,
            self,
            self.provider,
            FetchMode.ONLINE if online else FetchMode.OFFLINE,
            self.encoders,
            records,
            self.ctdb_provider,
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
        self._worker.start()

    def skip_track(self, number: int, kind: ReadPass) -> bool:
        if self._cancel is None:
            return False
        return self._cancel.skip_track((number, kind))

    def cancel(self) -> None:
        self.encoders.cancel()
        if self._cancel is not None:
            self._cancel.cancel()

    @Slot(object)
    def _forward_progress(self, event: JobProgress) -> None:
        # ENCODING is emitted only after the extraction session context closes.
        if event.phase == JobPhase.ENCODING:
            self._drive_finished = True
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
        self.idle.emit()
