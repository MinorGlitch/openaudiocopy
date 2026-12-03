"""EAC's offset test CD as the virtual drive reads it.

The disc is EAC's offset test CD written 30 samples late, as a writer with
that offset and no write correction would write it. Detect read sample offset
therefore finds 30, plus the virtual drive's own read offset.
"""

from openaudiocopy.core.models.units import SampleFrameCount, SampleFramePosition
from openaudiocopy.core.writing.offset_test_disc import TEST_FRAMES, offset_test_pcm


class OffsetTestPcm:
    """The test CD's audio, made on demand, `shift` samples late."""

    def __init__(self, shift: int) -> None:
        self.shift = shift

    def read(self, start: SampleFramePosition, count: SampleFrameCount) -> bytes:
        if count < 0:
            raise ValueError("Negative audio length")
        first = int(start) - self.shift
        begin = max(first, 0)
        end = min(first + int(count), TEST_FRAMES)
        pcm = bytearray(max(0, min(begin, first + int(count)) - first) * 4)
        if end > begin:
            pcm += offset_test_pcm(begin, end - begin)
        return bytes(pcm) + bytes(int(count) * 4 - len(pcm))
