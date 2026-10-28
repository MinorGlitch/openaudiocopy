"""Rebuild CUE locations from successfully planned split audio intervals."""

from openaudiocopy.core.models.output import CueIndex, CueSheet, CueTrack
from openaudiocopy.core.models.units import FRAMES_PER_SECTOR, SampleFramePosition

from .model import CueDocument
from .planning import SplitLayout


def split_cue(document: CueDocument, layout: SplitLayout, filename: str) -> CueSheet:
    offsets = {source.filename: source.timeline.start for source in layout.sources}
    tracks = []
    warnings = list(document.warnings)
    noncompliant = False
    for track in document.tracks:
        positions = []
        pregap = track.pregap
        original_one = next(i for i in track.indices if i.number == 1)
        one = offsets[original_one.filename] + original_one.frame
        for index in track.indices:
            position = offsets[index.filename] + index.frame
            location = next(
                (
                    (file, span)
                    for file in layout.output.files
                    for span in file.spans
                    if span.source.start <= position < span.source.end
                ),
                None,
            )
            if index.number == 0 and position == one:
                continue
            if location is None:
                if index.number != 0:
                    raise ValueError("A program index is missing from the split output")
                gap, remainder = divmod(one - position, FRAMES_PER_SECTOR)
                if remainder:
                    raise ValueError(
                        "The omitted pregap is not a whole number of CUE sectors"
                    )
                pregap += gap
                warnings.append(
                    f"Track {track.number:02d}: omitted pregap audio "
                    "is represented as silence."
                )
                continue
            file, span = location
            frame = span.file_start + position - span.source.start
            positions.append(
                CueIndex(index.number, file.filename, SampleFramePosition(frame))
            )
        if len({index.filename for index in positions}) > 1:
            noncompliant = True
        tracks.append(
            CueTrack(
                number=track.number,
                title=track.title,
                performer=track.performer,
                indices=tuple(positions),
                silence_pregap_sectors=pregap,
                flags=track.flags,
                silence_postgap_sectors=track.postgap,
                tags=track.tags,
            )
        )
    return CueSheet(
        filename,
        1,
        document.album,
        tuple(tracks),
        tuple(dict.fromkeys(warnings)),
        noncompliant,
        tags=document.tags,
    )
