"""Coordinate playback on the UI thread; stop both workers before releasing a source."""

import time
from collections.abc import Callable
from threading import Thread

from openaudiocopy_kernels import pcm_gain
from PySide6.QtCore import QObject, QThread, QTimer, Signal, Slot

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.loudness.model import GainMode
from openaudiocopy.core.loudness.tags import playback_gain
from openaudiocopy.core.models.encoding import AudioTags
from openaudiocopy.core.playback.buffer import PcmBuffer
from openaudiocopy.core.playback.emphasis import stream_audible
from openaudiocopy.core.playback.model import PlaybackState, Playlist
from openaudiocopy.core.playback.output import PcmOutput
from openaudiocopy.core.playback.source import (
    DeferredPlaybackSource,
    EmphasisPlaybackSource,
    PlaybackSource,
    TaggedPlaybackSource,
)

from .output_status import LatestOutputStatus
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
    position_changed = Signal()
    error = Signal(str)
    idle = Signal()
    volume_changed = Signal(float)
    device_changed = Signal(str)
    gain_mode_changed = Signal(str)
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
        self._position = 0
        self._status = LatestOutputStatus()
        self._reported_position = 0
        self.playlist: Playlist | None = None
        self.source: PlaybackSource | None = None
        self.device_id = ""
        self.volume = 1.0
        self.gain_mode = GainMode.OFF
        self._tags: AudioTags | None = None
        self._generation = 0
        self._base = 0
        self._cancel = CancellationToken()
        self._reader: Thread | None = None
        self._output_done = True
        self._pending: tuple[PlaybackSource, Playlist, int, AudioTags | None] | None = (
            None
        )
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
        self._worker.ended.connect(self._ended)
        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self._settle)

    @property
    def busy(self) -> bool:
        return self._reader is not None or not self._output_done

    @property
    def position(self) -> int:
        return self.current_position()

    def current_position(self) -> int:
        """Processed-audio position with bounded display interpolation."""
        if self._output_done or self._cancel.cancelled:
            return self._position
        current = self._base + self._status.read().position(time.monotonic())
        current = min(current, self.playlist.frames) if self.playlist else current
        return current

    def play(
        self,
        source: PlaybackSource,
        playlist: Playlist,
        position: int = 0,
        *,
        tags: AudioTags | None = None,
    ) -> None:
        if self._closing:
            return
        position = max(0, min(position, playlist.frames))
        if position == playlist.frames:
            self.stop()
            return
        self._pending = (source, playlist, position, tags)
        self._interrupt(PlaybackState.BUFFERING)

    def _interrupt(self, target: PlaybackState) -> None:
        self._position = self.current_position()
        self._target = target
        self._cancel.cancel()
        self.state = PlaybackState.STOPPING if self.busy else target
        self.changed.emit()
        self._timer.start()
        self._settle()

    def pause(self) -> None:
        if self.state == PlaybackState.PAUSED:
            if self.source is not None and self.playlist is not None:
                self.play(self.source, self.playlist, self.position, tags=self._tags)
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
            self._position = max(0, min(position, self.playlist.frames))
            self.position_changed.emit()
        else:
            self.play(self.source, self.playlist, position, tags=self._tags)

    def set_gain_mode(self, value: str) -> None:
        mode = GainMode(value)
        if self.gain_mode == mode:
            return
        self.gain_mode = mode
        self.gain_mode_changed.emit(mode.value)
        if self.busy and self._pending is None:
            self.seek(self.current_position())

    def set_volume(self, value: float) -> None:
        volume = max(0.0, min(value, 1.0))
        if volume == self.volume:
            return
        self.volume = volume
        self._volume.emit(self.volume)
        self.volume_changed.emit(self.volume)

    def current_levels(self) -> tuple[float, float]:
        if self._output_done or self._cancel.cancelled:
            return 0.0, 0.0
        left, right = self._status.take_levels()
        return left / 32768 * self.volume, right / 32768 * self.volume

    def set_device(self, identifier: str) -> None:
        if identifier == self.device_id:
            return
        self.device_id = identifier
        self.device_changed.emit(identifier)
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

    def _begin(
        self,
        source: PlaybackSource,
        playlist: Playlist,
        position: int,
        tags: AudioTags | None = None,
    ) -> None:
        self.source, self.playlist, self._position = source, playlist, position
        self._tags = tags
        gain_mode = self.gain_mode
        self._base = position
        self._status = LatestOutputStatus()
        self._reported_position = position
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
                prepared = (
                    source.prepare(cancel)
                    if isinstance(source, DeferredPlaybackSource)
                    else source
                )
                values = tags
                if values is None and gain_mode != GainMode.OFF:
                    values = (
                        prepared.playback_tags(cancel)
                        if isinstance(prepared, TaggedPlaybackSource)
                        else AudioTags()
                    )
                gain = playback_gain(values or AudioTags(), gain_mode)
                numerator = round(gain.multiplier * 1_000_000)
                received = 0
                expected = sum(region.frames for region in ranges)

                def consume(pcm: bytes) -> None:
                    nonlocal received
                    received += len(pcm) // 4
                    if received > expected:
                        raise ValueError("Playback source exceeded the requested range")
                    adjusted = (
                        pcm_gain(pcm, numerator, 1_000_000)
                        if numerator != 1_000_000
                        else pcm
                    )
                    buffer.put(adjusted, cancel)

                regions = (
                    prepared.emphasis_regions(cancel)
                    if isinstance(prepared, EmphasisPlaybackSource)
                    else ()
                )
                stream_audible(prepared, ranges, regions, cancel, consume)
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
                frames=sum(region.frames for region in ranges),
                status=self._status,
            )
        )
        self.changed.emit()

    def _poll_position(self) -> None:
        if self._output_done or self._cancel.cancelled:
            return
        status = self._status.read()
        state = PlaybackState.BUFFERING if status.buffering else PlaybackState.PLAYING
        self._position = self.current_position()
        if self.state != state:
            self.state = state
            self.changed.emit()
        if self._position != self._reported_position:
            self._reported_position = self._position
            self.position_changed.emit()

    @Slot(int, int, str)
    def _ended(self, generation: int, frames: int, error: str) -> None:
        if generation != self._generation:
            return
        self._position = self._base + frames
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
            self._poll_position()
            return
        if self._pending is not None:
            pending, self._pending = self._pending, None
            self._begin(*pending)
            return
        self._timer.stop()
        self.state = self._target
        if self.state != PlaybackState.PAUSED:
            # Workers have stopped and there is no pending request. Only pause
            # needs to retain the source for resume; finished playback does not.
            self.source = None
            self.playlist = None
            self._tags = None
        if self.state == PlaybackState.STOPPED:
            self._position = 0
        self.changed.emit()
        self.position_changed.emit()
        if self._error:
            error, self._error = self._error, ""
            self.error.emit(error)
        self.idle.emit()
