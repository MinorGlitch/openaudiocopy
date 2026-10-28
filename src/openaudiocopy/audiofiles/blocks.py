"""Bounded pull access to the shared callback-based WAV/FLAC reader."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from queue import Empty, Full, Queue
from threading import Thread

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange

from .source import FileSource


class _ReadCancellation(CancellationToken):
    def __init__(self, parent: CancellationToken) -> None:
        super().__init__()
        self.parent = parent

    @property
    def cancelled(self) -> bool:
        return super().cancelled or self.parent.cancelled

    def check(self) -> None:
        self.parent.check()
        super().check()


@dataclass(frozen=True, slots=True)
class _End:
    error: Exception | None = None


@contextmanager
def audio_blocks(
    source: FileSource, cancel: CancellationToken
) -> Iterator[Iterator[bytes]]:
    """Own one decoder until EOF or cancellation, including early consumer exit."""
    token = _ReadCancellation(cancel)
    pending: Queue[bytes | _End] = Queue(maxsize=4)

    def send(item: bytes | _End) -> None:
        while True:
            token.check()
            try:
                pending.put(item, timeout=0.025)
                return
            except Full:
                continue

    def consume(pcm: bytes) -> None:
        for start in range(0, len(pcm), 65536):
            send(pcm[start : start + 65536])

    def produce() -> None:
        try:
            error = None
            try:
                whole = SampleRange(
                    SampleFramePosition(0), SampleFramePosition(source.frames)
                )
                source.stream((whole,), token, consume)
            except Exception as failure:
                error = failure
            send(_End(error))
        except JobCancelled:
            pass

    def blocks() -> Iterator[bytes]:
        while True:
            token.check()
            try:
                item = pending.get(timeout=0.025)
            except Empty:
                continue
            if isinstance(item, _End):
                if item.error is not None:
                    raise item.error
                return
            yield item

    worker = Thread(target=produce, name="audio-file-reader")
    worker.start()
    try:
        yield blocks()
    finally:
        token.cancel()
        worker.join()
