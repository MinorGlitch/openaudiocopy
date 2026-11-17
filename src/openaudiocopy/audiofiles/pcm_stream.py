"""Select addressed PCM from a decoder without losing its preceding history."""

from collections.abc import Callable

from openaudiocopy.core.models.units import SampleRange


class PcmSlice:
    def __init__(
        self,
        frames: int,
        region: SampleRange,
        consume: Callable[[bytes], None],
    ) -> None:
        self.frames = frames
        self.region = region
        self.consume = consume
        self.pending = bytearray()
        self.received = 0

    def write(self, block: bytes) -> None:
        self.pending.extend(block)
        size = len(self.pending) // 4 * 4
        start = self.received
        self.received += size // 4
        if self.received > self.frames:
            raise ValueError("Decoder returned more audio than the declared length")

        left = max(start, self.region.start)
        right = min(self.received, self.region.end)
        if right > left:
            self.consume(bytes(self.pending[(left - start) * 4 : (right - start) * 4]))
        del self.pending[:size]

    def finish(self) -> None:
        if self.pending or self.received != self.frames:
            raise ValueError("Decoder returned an incomplete audio stream")
