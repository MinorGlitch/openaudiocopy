"""A bounded history of actual complete frames, kept oldest first."""

from collections.abc import Iterator


class AudioHistory:
    def __init__(self, capacity: int, frame_bytes: int) -> None:
        if capacity < 0 or frame_bytes <= 0 or capacity % frame_bytes:
            raise ValueError("History must contain whole PCM frames")
        self.capacity, self.frame_bytes = capacity, frame_bytes
        self._buffer = bytearray(capacity)
        self._next = 0
        self.size = 0

    @property
    def parts(self) -> Iterator[bytes]:
        """Yield only received audio, oldest first, in bounded write blocks."""
        if not self.size:
            return
        start = (self._next - self.size) % self.capacity
        remaining = self.size
        block_size = 65536 // self.frame_bytes * self.frame_bytes
        while remaining:
            count = min(remaining, block_size, self.capacity - start)
            yield bytes(self._buffer[start : start + count])
            remaining -= count
            start = (start + count) % self.capacity

    def append(self, block: bytes) -> None:
        if len(block) % self.frame_bytes:
            raise ValueError("Capture returned an incomplete PCM frame")
        if not self.capacity:
            return
        if not self._buffer:
            self._buffer = bytearray(self.capacity)
        if len(block) >= self.capacity:
            self._buffer[:] = block[-self.capacity :]
            self._next = 0
            self.size = self.capacity
            return
        first = min(len(block), self.capacity - self._next)
        self._buffer[self._next : self._next + first] = block[:first]
        self._buffer[: len(block) - first] = block[first:]
        self._next = (self._next + len(block)) % self.capacity
        self.size = min(self.capacity, self.size + len(block))

    def clear(self) -> None:
        self._buffer = bytearray()
        self.size = 0
        self._next = 0
