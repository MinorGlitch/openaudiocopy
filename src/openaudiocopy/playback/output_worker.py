"""Event-driven output pump; no device reads or blocking queue waits here."""

from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import QObject, QTimer, Signal, Slot

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.playback.buffer import PcmBuffer
from openaudiocopy.core.playback.output import PcmOutput


@dataclass(frozen=True, slots=True)
class OutputRun:
    generation: int
    buffer: PcmBuffer
    cancel: CancellationToken
    device_id: str
    volume: float


class OutputWorker(QObject):
    progress = Signal(int, int, bool)
    ended = Signal(int, int, str)

    def __init__(self, factory: Callable[[], PcmOutput]) -> None:
        super().__init__()
        self.factory = factory
        self.output: PcmOutput | None = None
        self.run: OutputRun | None = None
        self.timer: QTimer | None = None
        self.pending = b""
        self.position = 0
        self.level = 0.25

    @Slot(object)
    def start(self, run: OutputRun) -> None:
        assert self.run is None
        self.run = run
        self.level = run.volume
        self.pending = b""
        self.position = 0
        if self.timer is None:
            self.timer = QTimer(self)
            self.timer.setInterval(10)
            self.timer.timeout.connect(self.pump)
        self.timer.start()
        self.pump()

    @Slot(float)
    def set_volume(self, value: float) -> None:
        self.level = value
        if self.output is not None:
            self.output.volume(value)

    @Slot()
    def pump(self) -> None:
        run = self.run
        if run is None:
            return
        try:
            if run.cancel.cancelled:
                self.finish("")
                return
            finished, error, _size = run.buffer.status
            if error:
                self.finish(error)
                return
            if not self.pending:
                self.pending = run.buffer.take(4096 * 4)
            if self.pending and self.output is None:
                self.output = self.factory()
                self.output.open(run.device_id, self.level)
            if self.output is not None:
                count = self.output.write(self.pending)
                self.pending = self.pending[count:]
                self.position = self.output.position()
            finished, error, size = run.buffer.status
            empty = not self.pending and not size
            drained = self.output is None or self.output.drained()
            self.progress.emit(run.generation, self.position, empty and drained)
            if finished and empty and drained:
                self.finish(error)
        except Exception as error:
            self.finish(str(error))

    def finish(self, error: str) -> None:
        run = self.run
        assert run is not None
        if self.timer is not None:
            self.timer.stop()
        if self.output is not None:
            try:
                self.position = self.output.position()
            except Exception as failure:
                error = error or str(failure)
            try:
                self.output.close()
            except Exception as failure:
                error = error or str(failure)
        self.output = None
        self.run = None
        self.pending = b""
        self.ended.emit(run.generation, self.position, error)
