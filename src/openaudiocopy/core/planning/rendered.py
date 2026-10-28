"""Project planned source spans into the measured, possibly shortened output file."""

from dataclasses import replace

from openaudiocopy.core.models.output import AudioFile, OutputSpan
from openaudiocopy.core.models.trimming import TrimResult
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange


def retained_file(file: AudioFile, trim: TrimResult) -> AudioFile | None:
    if trim.input_frames != file.frames:
        raise ValueError("Trim measurement belongs to a different file extent")
    spans = []
    for span in file.spans:
        mapped = trim.map_range(span.file_range)
        if mapped is None:
            continue
        source_start = (
            span.source.start + mapped.start + trim.leading_frames - span.file_start
        )
        spans.append(
            OutputSpan(
                track_number=span.track_number,
                source=SampleRange(
                    SampleFramePosition(source_start),
                    SampleFramePosition(source_start + mapped.frames),
                ),
                file_start=mapped.start,
            )
        )
    return replace(file, spans=tuple(spans)) if spans else None
