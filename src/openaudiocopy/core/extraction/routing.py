"""Route a track stream to file segments without buffering or rereading audio."""

from collections.abc import Mapping

from openaudiocopy.core.models.output import AudioFile
from openaudiocopy.core.models.units import (
    FRAME_BYTES,
    SampleFramePosition,
    SampleRange,
)

from .stream import PcmSink


class FileRouter:
    def __init__(
        self,
        number: int,
        extent: SampleRange,
        files: tuple[AudioFile, ...],
        targets: Mapping[str, PcmSink],
    ) -> None:
        self._position = extent.start
        self._end = extent.end
        self._destinations = sorted(
            (
                (span.source, targets[file.filename])
                for file in files
                for span in file.spans
                if span.track_number == number
            ),
            key=lambda pair: pair[0].start,
        )
        position = extent.start
        for source, _target in self._destinations:
            if source.start != position:
                raise ValueError("Output segments must partition the selected audio")
            position = source.end
        if position != extent.end:
            raise ValueError("Output segments do not cover the selected audio")

    def write(self, pcm: bytes) -> int:
        end = self._position + len(pcm) // FRAME_BYTES
        if len(pcm) % FRAME_BYTES or end > self._end:
            raise ValueError("Audio exceeds the planned output segments")
        for source, target in self._destinations:
            first, last = max(self._position, source.start), min(end, source.end)
            if first >= last:
                continue
            data = pcm[
                (first - self._position) * FRAME_BYTES : (last - self._position)
                * FRAME_BYTES
            ]
            if target.write(data) != len(data):
                raise OSError("Short PCM output write")
        self._position = SampleFramePosition(end)
        return len(pcm)

    def skip(self, frames: int) -> None:
        end = self._position + frames
        if frames < 0 or end > self._end:
            raise ValueError("Omitted audio exceeds the planned output segments")
        for source, target in self._destinations:
            first, last = max(self._position, source.start), min(end, source.end)
            if first < last:
                target.skip(last - first)
        self._position = SampleFramePosition(end)
