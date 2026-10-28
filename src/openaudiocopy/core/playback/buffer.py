"""Bounded single-producer PCM queue. Output never waits for source I/O."""

from collections import deque
from threading import Condition

from openaudiocopy.core.control import CancellationToken


class PcmBuffer:
    def __init__(self, capacity: int = 44100 * 4 * 2) -> None:
        if capacity < 4 or capacity % 4:
            raise ValueError("PCM capacity must contain whole stereo frames")
        self.capacity = capacity
        self._parts: deque[bytes] = deque()
        self._size = 0
        self._condition = Condition()
        self._finished = False
        self._error = ""

    def put(self, pcm: bytes, cancel: CancellationToken) -> None:
        if len(pcm) % 4:
            raise ValueError("Playback source returned a partial stereo frame")
        offset = 0
        while offset < len(pcm):
            cancel.check()
            with self._condition:
                if self._size == self.capacity:
                    self._condition.wait(0.025)
                    continue
                count = min(len(pcm) - offset, self.capacity - self._size)
                self._parts.append(pcm[offset : offset + count])
                self._size += count
                offset += count

    def take(self, maximum: int) -> bytes:
        maximum -= maximum % 4
        with self._condition:
            parts = []
            remaining = maximum
            while self._parts and remaining:
                part = self._parts.popleft()
                count = min(len(part), remaining)
                parts.append(part[:count])
                if count < len(part):
                    self._parts.appendleft(part[count:])
                remaining -= count
                self._size -= count
            self._condition.notify_all()
            return b"".join(parts)

    def finish(self, error: str = "") -> None:
        with self._condition:
            self._finished = True
            self._error = error
            self._condition.notify_all()

    @property
    def status(self) -> tuple[bool, str, int]:
        with self._condition:
            return self._finished, self._error, self._size
