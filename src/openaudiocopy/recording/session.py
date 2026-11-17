"""One writer thread owns recording state, history and file publication."""

from collections import deque
from dataclasses import replace
from threading import Condition, Thread

from openaudiocopy.core.recording.history import AudioHistory
from openaudiocopy.core.recording.model import (
    RecordingSettings,
    RecordingState,
    RecordingStatus,
)

from .files import RecordingFile


class RecordingSession:
    def __init__(self, settings: RecordingSettings) -> None:
        self.settings = settings
        self._condition = Condition()
        self._items: deque[bytes | str] = deque()
        self._queued_bytes = 0
        self._capacity = settings.format.sample_rate * settings.format.frame_bytes * 2
        self._finished = False
        self._discard = False
        self._error = ""
        self._status = RecordingStatus(state=RecordingState.LISTENING)
        self.thread = Thread(target=self._run, name="recording-writer")

    def start(self) -> None:
        self.thread.start()

    @property
    def accepting(self) -> bool:
        with self._condition:
            return not self._finished

    @property
    def status(self) -> RecordingStatus:
        with self._condition:
            return self._status

    def _update(self, status: RecordingStatus) -> None:
        with self._condition:
            self._status = status

    def send(self, item: bytes | str) -> None:
        if isinstance(item, bytes):
            if len(item) % self.settings.format.frame_bytes:
                raise ValueError("Capture returned an incomplete PCM frame")
            if len(item) > 65536:
                raise ValueError("Capture blocks must be bounded")
        elif item not in ("record", "pause", "resume"):
            raise ValueError("Unknown recording command")
        with self._condition:
            if self._finished:
                return
            count = len(item) if isinstance(item, bytes) else 0
            if self._queued_bytes + count > self._capacity or len(self._items) >= 512:
                self._error = "Recording could not keep up with input; audio was lost"
                self._finished = True
                self._condition.notify_all()
                raise OSError(self._error)
            self._items.append(item)
            self._queued_bytes += count
            self._condition.notify()

    def stop(self, error: str = "", *, discard: bool = False) -> None:
        with self._condition:
            self._finished = True
            self._error = self._error or error
            self._discard |= discard
            self._condition.notify_all()

    def _take(self) -> bytes | str | None:
        with self._condition:
            while not self._items and not self._finished:
                self._condition.wait()
            if self._discard or not self._items:
                return None
            item = self._items.popleft()
            if isinstance(item, bytes):
                self._queued_bytes -= len(item)
            return item

    def _run(self) -> None:
        settings = self.settings
        history = AudioHistory(settings.history_bytes, settings.format.frame_bytes)
        file: RecordingFile | None = None
        state = RecordingState.LISTENING
        frames = received = 0
        output = None
        try:
            while (item := self._take()) is not None:
                if item == "record" and state == RecordingState.LISTENING:
                    file = RecordingFile(settings.destination, settings.format)
                    for block in history.parts:
                        file.append(block)
                    frames = history.size // settings.format.frame_bytes
                    history.clear()
                    state = RecordingState.RECORDING
                elif item == "pause" and state == RecordingState.RECORDING:
                    state = RecordingState.PAUSED
                elif item == "resume" and state == RecordingState.PAUSED:
                    state = RecordingState.RECORDING
                elif isinstance(item, bytes):
                    received += len(item) // settings.format.frame_bytes
                    if state == RecordingState.LISTENING:
                        history.append(item)
                    elif state == RecordingState.RECORDING:
                        assert file is not None
                        file.append(item)
                        frames += len(item) // settings.format.frame_bytes
                self._update(
                    RecordingStatus(
                        state=state,
                        frames=frames,
                        received_frames=received,
                        history_frames=history.size // settings.format.frame_bytes,
                    )
                )
        except Exception as error:
            self.stop(str(error))
        finally:
            history.clear()
            with self._condition:
                self._items.clear()
                self._queued_bytes = 0
                error, discard = self._error, self._discard
                self._finished = True
            if file is not None:
                frames = file.size // settings.format.frame_bytes
                try:
                    if discard or file.size == 0:
                        file.discard()
                    else:
                        self._update(
                            replace(self.status, state=RecordingState.FINISHING)
                        )
                        output = file.finish()
                except Exception as failure:
                    file.stream.close()
                    error = (error + "; " if error else "") + str(failure)
                    error += f". Working audio: {file.temporary}"
            state = RecordingState.COMPLETE if output else RecordingState.DISCARDED
            if error:
                state = RecordingState.FAILED
            self._update(
                replace(
                    self.status, state=state, frames=frames, path=output, error=error
                )
            )
