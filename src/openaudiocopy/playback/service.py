"""UI-thread orchestration. Source and output workers settle before any handoff."""

from collections.abc import Callable
from threading import Thread

from PySide6.QtCore import QObject, QThread, QTimer, Signal, Slot

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.playback.buffer import PcmBuffer
from openaudiocopy.core.playback.model import PlaybackState, Playlist
from openaudiocopy.core.playback.output import PcmOutput
from openaudiocopy.core.playback.source import PlaybackSource

from .output_worker import OutputRun, OutputWorker


def qt_output() -> PcmOutput:
    # Import only when sound is requested; an unavailable native audio backend
    # must not prevent headless extraction or the rest of the desktop UI.
    try:
        from .qt_output import QtPcmOutput
    except ImportError as error:
        raise RuntimeError(f"Audio playback is unavailable: {error}") from error
    return QtPcmOutput()


class PlaybackService(QObject):
    changed = Signal()
    error = Signal(str)
    idle = Signal()
    _start_output = Signal(object)
    _volume = Signal(float)

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        output_factory: Callable[[], PcmOutput] = qt_output,
    ) -> None:
        super().__init__(parent)
        self.state = PlaybackState.STOPPED
        self.position = 0
        self.playlist: Playlist | None = None
        self.source: PlaybackSource | None = None
        self.device_id = ""
        self.volume = 0.25
        self._generation = 0
        self._base = 0
        self._cancel = CancellationToken()
        self._reader: Thread | None = None
        self._output_done = True
        self._pending: tuple[PlaybackSource, Playlist, int] | None = None
        self._target = PlaybackState.STOPPED
        self._error = ""
        self._closing = False
        self._closed = False

        self._thread = QThread(self)
        self._worker = OutputWorker(output_factory)
        self._worker.moveToThread(self._thread)
        self._thread.finished.connect(self._worker.deleteLater)
        self._start_output.connect(self._worker.start)
        self._volume.connect(self._worker.set_volume)
        self._worker.progress.connect(self._progress)
        self._worker.ended.connect(self._ended)
        self._timer = QTimer(self)
        self._timer.setInterval(10)
        self._timer.timeout.connect(self._settle)

    @property
    def busy(self) -> bool:
        return self._reader is not None or not self._output_done

    def play(
        self, source: PlaybackSource, playlist: Playlist, position: int = 0
    ) -> None:
        if self._closing:
            return
        position = max(0, min(position, playlist.frames))
        if position == playlist.frames:
            self.stop()
            return
        self._pending = (source, playlist, position)
        self._interrupt(PlaybackState.BUFFERING)

    def _interrupt(self, target: PlaybackState) -> None:
        self._target = target
        self._cancel.cancel()
        self.state = PlaybackState.STOPPING if self.busy else target
        self.changed.emit()
        self._timer.start()
        self._settle()

    def pause(self) -> None:
        if self.state == PlaybackState.PAUSED:
            if self.source is not None and self.playlist is not None:
                self.play(self.source, self.playlist, self.position)
            return
        self._pending = None
        self._interrupt(PlaybackState.PAUSED)

    def stop(self) -> None:
        self._pending = None
        self._interrupt(PlaybackState.STOPPED)

    def seek(self, position: int) -> None:
        if self.source is None or self.playlist is None:
            return
        if self.state in (PlaybackState.STOPPED, PlaybackState.FAILED) or (
            self.state == PlaybackState.STOPPING and self._pending is None
        ):
            # A late seek or output-device change cannot revive an explicit stop.
            # Consecutive seeks still replace a pending playback request.
            return
        if self.state == PlaybackState.PAUSED:
            self.position = max(0, min(position, self.playlist.frames))
            self.changed.emit()
        else:
            self.play(self.source, self.playlist, position)

    def set_volume(self, value: float) -> None:
        self.volume = max(0.0, min(value, 1.0))
        self._volume.emit(self.volume)

    def set_device(self, identifier: str) -> None:
        if identifier == self.device_id:
            return
        self.device_id = identifier
        if self.busy:
            self.seek(self.position)

    def shutdown(self) -> bool:
        if self._closed:
            return True
        self._closing = True
        self.stop()
        if self.busy:
            return False
        self._thread.quit()
        if not self._thread.wait(20):
            return False
        self._closed = True
        return True

    def _begin(self, source: PlaybackSource, playlist: Playlist, position: int) -> None:
        self.source, self.playlist, self.position = source, playlist, position
        self._base = position
        self._generation += 1
        self._cancel = CancellationToken()
        self._error = ""
        self._output_done = False
        self.state = PlaybackState.BUFFERING
        self._target = PlaybackState.STOPPED
        buffer = PcmBuffer()
        cancel = self._cancel
        ranges = playlist.remaining(position)

        def read() -> None:
            try:
                received = 0
                expected = sum(region.frames for region in ranges)

                def consume(pcm: bytes) -> None:
                    nonlocal received
                    received += len(pcm) // 4
                    if received > expected:
                        raise ValueError("Playback source exceeded the requested range")
                    buffer.put(pcm, cancel)

                source.stream(ranges, cancel, consume)
                if received != expected:
                    raise ValueError("Playback source ended before the requested range")
                buffer.finish()
            except JobCancelled:
                buffer.finish()
            except Exception as error:
                buffer.finish(str(error))

        self._reader = Thread(target=read, name="audio-playback-reader")
        self._reader.start()
        if not self._thread.isRunning():
            self._thread.start()
        self._start_output.emit(
            OutputRun(
                generation=self._generation,
                buffer=buffer,
                cancel=cancel,
                device_id=self.device_id,
                volume=self.volume,
            )
        )
        self.changed.emit()

    @Slot(int, int, bool)
    def _progress(self, generation: int, frames: int, buffering: bool) -> None:
        if generation != self._generation or self._cancel.cancelled:
            return
        self.position = self._base + frames
        self.state = PlaybackState.BUFFERING if buffering else PlaybackState.PLAYING
        self.changed.emit()

    @Slot(int, int, str)
    def _ended(self, generation: int, frames: int, error: str) -> None:
        if generation != self._generation:
            return
        self.position = self._base + frames
        self._output_done = True
        self._error = error
        self._cancel.cancel()
        if error:
            self._pending = None
            self._target = PlaybackState.FAILED
        self._settle()

    @Slot()
    def _settle(self) -> None:
        if self._reader is not None and not self._reader.is_alive():
            self._reader.join()
            self._reader = None
        if self.busy:
            return
        if self._pending is not None:
            pending, self._pending = self._pending, None
            self._begin(*pending)
            return
        self._timer.stop()
        self.state = self._target
        if self.state == PlaybackState.STOPPED:
            self.position = 0
        self.changed.emit()
        if self._error:
            error, self._error = self._error, ""
            self.error.emit(error)
        self.idle.emit()
