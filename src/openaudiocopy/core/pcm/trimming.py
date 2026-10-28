"""Buffer-independent detection of complete zero sectors at file boundaries."""

from openaudiocopy.core.models.trimming import TrimResult
from openaudiocopy.core.models.units import (
    FRAME_BYTES,
    FRAMES_PER_SECTOR,
    SECTOR_BYTES,
    SampleFrameCount,
)

ZERO_SECTOR = bytes(SECTOR_BYTES)


class SilenceBounds:
    def __init__(self) -> None:
        self._pending = bytearray()
        self._sectors = 0
        self._first: int | None = None
        self._end = 0

    def update(self, pcm: bytes) -> None:
        if len(pcm) % FRAME_BYTES:
            raise ValueError("Silence trimming requires complete stereo frames")
        self._pending.extend(pcm)
        complete = len(self._pending) // SECTOR_BYTES * SECTOR_BYTES
        for offset in range(0, complete, SECTOR_BYTES):
            if self._pending[offset : offset + SECTOR_BYTES] != ZERO_SECTOR:
                if self._first is None:
                    self._first = self._sectors * FRAMES_PER_SECTOR
                self._end = (self._sectors + 1) * FRAMES_PER_SECTOR
            self._sectors += 1
        del self._pending[:complete]

    def result(self) -> TrimResult:
        complete = self._sectors * FRAMES_PER_SECTOR
        frames = complete + len(self._pending) // FRAME_BYTES
        first = self._first
        end = self._end
        if self._pending:
            # A partial final sector is never eligible for whole-sector removal.
            first = complete if first is None else first
            end = frames
        if first is None:
            first = end = frames
        return TrimResult(
            SampleFrameCount(frames),
            SampleFrameCount(first),
            SampleFrameCount(frames - end),
        )
