"""Event-driven output pump; no device reads or blocking queue waits here."""

from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import QObject, Qt, QTimer, Signal, Slot

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.playback.buffer import PcmBuffer
from openaudiocopy.core.playback.levels import PlaybackLevels
from openaudiocopy.core.playback.output import PcmOutput

from .output_status import LatestOutputStatus

PREBUFFER_FRAMES = 11025
REFILL_FRAMES = 8192
MAX_REFILL_WRITES = 8


@dataclass(frozen=True, slots=True)
class OutputRun:
    generation: int
    buffer: PcmBuffer
    cancel: CancellationToken
    device_id: str
    volume: float
    frames: int
    status: LatestOutputStatus


class OutputWorker(QObject):
    ended = Signal(int, int, str)

    def __init__(self, factory: Callable[[], PcmOutput]) -> None:
        super().__init__()
        self.factory = factory
        self.output: PcmOutput | None = None
        self.run: OutputRun | None = None
        self.timer: QTimer | None = None
        self.pending = b""
        self.position = 0
        self.level = 1.0
        self.submitted = 0
        self.priming = True
        self.meter = PlaybackLevels()

    @Slot(object)
    def start(self, run: OutputRun) -> None:
        assert self.run is None
        self.run = run
        self.level = run.volume
        self.pending = b""
        self.position = 0
        self.submitted = 0
        self.priming = True
        self.meter = PlaybackLevels()
        if self.timer is None:
            self.timer = QTimer(self)
            self.timer.setTimerType(Qt.TimerType.PreciseTimer)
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
            finished, error, size = run.buffer.status
            if error:
                self.finish(error)
                return

            if self.priming:
                needed = min(PREBUFFER_FRAMES, run.frames - self.submitted) * 4
                if not finished and size + len(self.pending) < needed:
                    run.status.update(self.position, self.submitted, True)
                    return
                self.priming = False

            # Refill all currently available sink space, rather than transferring
            # just one source block per timer tick. Bound calls even for an output
            # that accepts tiny writes or consumes everything immediately.
            for _ in range(MAX_REFILL_WRITES):
                if run.cancel.cancelled:
                    self.finish("")
                    return
                if not self.pending:
                    self.pending = run.buffer.take(REFILL_FRAMES * 4)
                if not self.pending:
                    break
                if self.output is None:
                    self.output = self.factory()
                    self.output.open(run.device_id, self.level)
                count = self.output.write(self.pending)
                if count < 0 or count > len(self.pending) or count % 4:
                    raise ValueError("Audio output accepted an invalid frame count")
                if count:
                    self.meter.append(self.pending[:count], self.submitted)
                self.pending = self.pending[count:]
                self.submitted += count // 4
                if not count:
                    break

            if self.output is not None:
                self.position = self.output.position()
            finished, error, size = run.buffer.status
            empty = not self.pending and not size
            drained = self.output is None or self.output.drained()
            buffering = empty and drained
            levels = self.meter.at(self.position)
            run.status.update(self.position, self.submitted, buffering, levels)
            if finished and empty and drained:
                self.finish(error)
            elif buffering:
                self.priming = True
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
        run.status.update(self.position, self.submitted, True)
        self.ended.emit(run.generation, self.position, error)
