"""Scripted capture inputs and recorded sessions."""

import struct
import wave
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from queue import Empty, Queue
from threading import get_ident

from pytestqt.qtbot import QtBot

from openaudiocopy.core.models.pcm import PcmFormat
from openaudiocopy.recording.service import RecordingService
from openaudiocopy.recording.session import RecordingSession


class Input:
    def __init__(self) -> None:
        self.blocks: Queue[bytes | Exception] = Queue()
        self.thread = 0
        self.closed = False

    def open(self, identifier: str, format: PcmFormat) -> None:
        self.thread = get_ident()

    def available_bytes(self) -> int:
        with self.blocks.mutex:
            if any(isinstance(value, Exception) for value in self.blocks.queue):
                raise OSError("Input disconnected")
            return sum(
                len(value) for value in self.blocks.queue if isinstance(value, bytes)
            )

    def read(self, maximum: int) -> bytes:
        assert self.thread == get_ident()
        try:
            value = self.blocks.get_nowait()
        except Empty:
            return b""
        if isinstance(value, Exception):
            raise value
        assert len(value) <= maximum
        return value

    def close(self) -> None:
        assert self.thread == get_ident()
        self.closed = True


@contextmanager
def capture(qtbot: QtBot) -> Iterator[RecordingService]:
    service = RecordingService()
    try:
        yield service
    finally:
        service.shutdown()
        qtbot.waitUntil(lambda: not service.busy, timeout=10000)
        qtbot.waitUntil(lambda: not service._timer.isActive())


def pcm(first: int, count: int) -> bytes:
    return b"".join(struct.pack("<hh", n, -n) for n in range(first, first + count))


def read(path: Path) -> bytes:
    with wave.open(str(path), "rb") as file:
        return file.readframes(file.getnframes())


def finish(session: RecordingSession) -> None:
    session.stop()
    session.thread.join(5)
    assert not session.thread.is_alive()
