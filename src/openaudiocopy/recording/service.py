"""UI lifecycle only; capture and disk writing have separate worker threads."""

from collections.abc import Callable

from PySide6.QtCore import QObject, QThread, QTimer, Signal, Slot

from openaudiocopy.core.playback.output import PcmOutput
from openaudiocopy.core.recording.model import (
    PcmInput,
    RecordingSettings,
    RecordingStatus,
)

from .capture import CaptureRun, CaptureWorker, InputLevels
from .session import RecordingSession


class RecordingService(QObject):
    changed = Signal()
    finished = Signal(object)
    warning = Signal(str)
    _begin = Signal(object)
    _command = Signal(str)
    _monitor = Signal(bool)
    _volume = Signal(float)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.session: RecordingSession | None = None
        self.levels = InputLevels()
        self._thread: QThread | None = None
        self._worker: CaptureWorker | None = None
        self._capture_done = True
        self._timer = QTimer(self)
        self._timer.setInterval(40)
        self._timer.timeout.connect(self._settle)

    @property
    def busy(self) -> bool:
        return (
            not self._capture_done
            or (self.session is not None and self.session.thread.is_alive())
            or (self._thread is not None and self._thread.isRunning())
        )

    @property
    def status(self) -> RecordingStatus:
        return self.session.status if self.session else RecordingStatus()

    def start(
        self,
        settings: RecordingSettings,
        identifier: str,
        input_factory: Callable[[], PcmInput],
        output_factory: Callable[[], PcmOutput],
        *,
        output_id: str = "",
        volume: float = 1.0,
        monitor: bool = False,
        record: bool = False,
    ) -> None:
        if self.busy:
            raise ValueError("A recording is already running")
        self.session = RecordingSession(settings)
        self.levels = InputLevels()
        self._capture_done = False
        self._thread = QThread(self)
        self._worker = CaptureWorker()
        self._worker.moveToThread(self._thread)
        self._thread.finished.connect(self._worker.deleteLater)
        self._begin.connect(self._worker.start)
        self._command.connect(self._worker.command)
        self._monitor.connect(self._worker.monitor)
        self._volume.connect(self._worker.set_volume)
        self._worker.ended.connect(self._ended)
        self._worker.warning.connect(self.warning)
        self._thread.start()
        self._begin.emit(
            CaptureRun(
                identifier,
                settings,
                self.session,
                self.levels,
                input_factory,
                output_factory,
                output_id,
                volume,
                monitor,
                record,
            )
        )
        self._timer.start()
        self.changed.emit()

    def command(self, command: str) -> None:
        if self.busy and not self._capture_done:
            self._command.emit(command)

    def monitor(self, enabled: bool) -> None:
        self._monitor.emit(enabled)

    def set_volume(self, value: float) -> None:
        self._volume.emit(value)

    @Slot()
    def _ended(self) -> None:
        self._capture_done = True
        if self._thread is not None:
            self._thread.quit()

    @Slot()
    def _settle(self) -> None:
        self.changed.emit()
        if self.busy:
            return
        self._timer.stop()
        self._worker = None
        if self._thread is not None:
            self._thread.deleteLater()
            self._thread = None
        self.finished.emit(self.status)

    def shutdown(self, *, discard: bool = False) -> bool:
        if self.busy:
            self.command("discard" if discard else "stop")
            return False
        return True
