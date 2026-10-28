"""A PCM output belongs exclusively to its output worker."""

from typing import Protocol


class PcmOutput(Protocol):
    def open(self, device_id: str, volume: float) -> None: ...
    def write(self, pcm: bytes) -> int:
        """Nonblocking write; return accepted source bytes, in whole frames."""
        ...

    def position(self) -> int:
        """Consumed source frames, excluding underrun silence."""
        ...

    def drained(self) -> bool: ...
    def volume(self, value: float) -> None: ...
    def close(self) -> None:
        """Discard queued sound immediately."""
        ...
