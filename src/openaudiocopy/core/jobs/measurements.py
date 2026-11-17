"""Accumulate streamed reader measurements without retaining per-read history."""

from dataclasses import replace

from openaudiocopy.core.models.measurements import ExtractionMeasurements, ReadEffort
from openaudiocopy.core.models.output import AudioFile
from openaudiocopy.core.models.units import SampleFrameOffset, SampleRange


class FileMeasurements:
    def __init__(self, files: tuple[AudioFile, ...], correction: int) -> None:
        self.files = files
        self.correction = correction
        self._values = {file.filename: ExtractionMeasurements() for file in files}

    def _affected(self, number: int, source: SampleRange) -> tuple[str, ...]:
        track_files = tuple(
            file
            for file in self.files
            if any(span.track_number == number for span in file.spans)
        )
        affected = tuple(
            file.filename
            for file in track_files
            if any(
                span.track_number == number
                and span.source.start < source.end
                and source.start < span.source.end
                for span in file.spans
            )
        )
        # Track verification may need context beyond selected output. That
        # work still belongs to this track, rather than disappearing from speed.
        return affected or tuple(file.filename for file in track_files)

    def reading(self, number: int, source: SampleRange, seconds: float) -> None:
        files = self._affected(number, source)
        for name in files:
            previous = self._values[name]
            self._values[name] = replace(
                previous,
                read_seconds=previous.read_seconds + seconds,
                shared_read=previous.shared_read or len(files) > 1,
            )

    def effort(self, number: int, work: ReadEffort) -> None:
        corrected = work.source.shifted(SampleFrameOffset(-self.correction))
        files = self._affected(number, corrected)
        for name in files:
            previous = self._values[name]
            self._values[name] = replace(
                previous,
                baseline_sectors=previous.baseline_sectors + work.baseline_sectors,
                requested_sectors=previous.requested_sectors + work.requested_sectors,
                shared_read=previous.shared_read or len(files) > 1,
            )

    def processing(self, filename: str, seconds: float) -> None:
        previous = self._values[filename]
        self._values[filename] = replace(
            previous, processing_seconds=previous.processing_seconds + seconds
        )

    def result(self, filename: str) -> ExtractionMeasurements:
        return self._values[filename]

    def pending(
        self, number: int, work: ReadEffort, seconds: float
    ) -> dict[str, ExtractionMeasurements]:
        """Snapshot an in-flight block without counting it twice at completion."""
        saved = self._values
        self._values = saved.copy()
        try:
            self.effort(number, work)
            self.reading(number, work.source, seconds)
            return self._values.copy()
        finally:
            self._values = saved
