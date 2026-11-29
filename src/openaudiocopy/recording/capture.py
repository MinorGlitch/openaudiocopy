"""Capture and optional listening run on a dedicated Qt event loop."""

import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from threading import Lock

import numpy as np
from PySide6.QtCore import QObject, Qt, QTimer, Signal, Slot

from openaudiocopy.core.playback.output import PcmOutput
from openaudiocopy.core.recording.model import PcmInput, RecordingSettings

from .session import RecordingSession


class InputLevels:
    def __init__(self) -> None:
        self._lock = Lock()
        self._levels = (0.0, 0.0)

    def add(self, block: bytes, settings: RecordingSettings) -> None:
        format = settings.format
        samples = np.frombuffer(
            block, dtype="<i2" if format.bits_per_sample == 16 else "<i4"
        )
        values = samples.reshape(-1, format.channels).astype(np.int64)
        peaks = np.abs(values).max(axis=0) / (1 << (format.bits_per_sample - 1))
        right = float(peaks[1]) if format.channels == 2 else 0.0
        with self._lock:
            self._levels = (
                max(self._levels[0], float(peaks[0])),
                max(self._levels[1], right),
            )

    def take(self) -> tuple[float, float]:
        with self._lock:
            levels, self._levels = self._levels, (0.0, 0.0)
            return levels


@dataclass(frozen=True, slots=True)
class CaptureRun:
    identifier: str
    settings: RecordingSettings
    session: RecordingSession
    levels: InputLevels
    input_factory: Callable[[], PcmInput]
    output_factory: Callable[[], PcmOutput]
    output_id: str
    volume: float
    monitor: bool
    record: bool


class CaptureWorker(QObject):
    ended = Signal()
    warning = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self.run: CaptureRun | None = None
        self.input: PcmInput | None = None
        self.output: PcmOutput | None = None
        self._pending = bytearray()
        self._listening = b""
        self._timer: QTimer | None = None
        self._stopping = False
        self._last_audio = 0.0

    @Slot(object)
    def start(self, run: CaptureRun) -> None:
        self.run = run
        try:
            run.session.start()
            self.input = run.input_factory()
            self.input.open(run.identifier, run.settings.format)
            self._last_audio = time.monotonic()
            if run.record:
                run.session.send("record")
            if run.monitor:
                self.monitor(True)
            self._timer = QTimer(self)
            self._timer.setTimerType(Qt.TimerType.PreciseTimer)
            self._timer.setInterval(10)
            self._timer.timeout.connect(self._poll)
            self._timer.start()
        except Exception as error:
            self._stop(str(error))

    def _read(self, *, boundary: bool = False) -> None:
        assert self.input is not None and self.run is not None
        width = self.run.settings.format.frame_bytes
        # Sample the backlog once. Chasing input as it arrives would queue one
        # tiny block per frame and exhaust the writer's bounded queue.
        backlog = self.input.available_bytes()
        remaining = min(8 * 32768, backlog)
        if boundary:
            # Finish audio already received when the command arrives.
            remaining = backlog
            if not 0 <= remaining <= self.run.settings.format.sample_rate * width * 2:
                raise OSError("The input backlog exceeded the recording buffer limit")
        while remaining:
            maximum = min(remaining, 32768)
            data = self.input.read(maximum)
            if not data:
                if boundary:
                    raise OSError("The input did not supply its pending audio")
                break
            self._last_audio = time.monotonic()
            if len(data) > maximum:
                raise ValueError("The input exceeded its capture block limit")
            remaining -= len(data)
            self._pending.extend(data)
            count = len(self._pending) // width * width
            if count:
                block = bytes(self._pending[:count])
                del self._pending[:count]
                self.run.session.send(block)
                self.run.levels.add(block, self.run.settings)
                if self.output is not None:
                    capacity = self.run.settings.format.sample_rate * width // 10
                    capacity -= capacity % width
                    self._listening = (self._listening + block)[-capacity:]

    @Slot()
    def _poll(self) -> None:
        if self._stopping:
            return
        assert self.run is not None
        if not self.run.session.accepting:
            self._stop()
            return
        try:
            self._read()
            if time.monotonic() - self._last_audio > 5:
                raise OSError("The recording input stopped supplying audio")
        except Exception as error:
            self._stop(str(error))
            return
        if self.output is not None and self._listening:
            try:
                written = self.output.write(self._listening)
                self._listening = self._listening[written:]
            except Exception as error:
                self.monitor(False)
                self.warning.emit(f"Listening stopped: {error}")

    @Slot(str)
    def command(self, command: str) -> None:
        if self._stopping or self.run is None:
            return
        if command == "discard":
            self._stop(discard=True)
            return
        try:
            # Commands and complete input blocks share one ordered writer queue.
            # Pausing removes time from the recording, not from device monitoring.
            self._read(boundary=True)
            if command == "stop":
                error = (
                    "Input ended with an incomplete PCM frame" if self._pending else ""
                )
                self._stop(error)
            else:
                self.run.session.send(command)
        except Exception as error:
            self._stop(str(error))

    @Slot(bool)
    def monitor(self, enabled: bool) -> None:
        if self.run is None or self._stopping:
            return
        if not enabled:
            if self.output is not None:
                try:
                    self.output.close()
                except Exception as error:
                    self.warning.emit(f"Listening stopped: {error}")
            self.output = None
            self._listening = b""
            return
        if self.output is None:
            try:
                self.output = self.run.output_factory()
                self.output.open(self.run.output_id, self.run.volume)
            except Exception as error:
                self.monitor(False)
                self.warning.emit(f"Listening is unavailable: {error}")

    @Slot(float)
    def set_volume(self, value: float) -> None:
        value = max(0.0, min(1.0, value))
        if self.run is not None:
            self.run = replace(self.run, volume=value)
        if self.output is not None:
            try:
                self.output.volume(value)
            except Exception as error:
                self.monitor(False)
                self.warning.emit(f"Listening stopped: {error}")

    def _stop(self, error: str = "", *, discard: bool = False) -> None:
        if self._stopping:
            return
        if self._timer is not None:
            self._timer.stop()
        try:
            self.monitor(False)
            if self.input is not None:
                self.input.close()
        except Exception as failure:
            error = error or str(failure)
        self._stopping = True
        self.input = None
        self._pending.clear()
        if self.run is not None:
            self.run.session.stop(error, discard=discard)
        self.ended.emit()
