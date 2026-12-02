"""The CUE sheet beside a preset's files."""

from dataclasses import replace
from pathlib import Path

from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.output import CueSheet

from .emphasis import corrected_cue


def preset_cue_sheet(sheet: CueSheet, preset: OutputPreset) -> CueSheet:
    """Name the preset's files, and drop PRE from a corrected copy's flags."""
    if preset.deemphasis:
        sheet = corrected_cue(sheet)
    return replace(
        sheet,
        tracks=tuple(
            replace(
                track,
                indices=tuple(
                    replace(
                        index,
                        filename=str(
                            Path(index.filename).with_suffix(preset.extension)
                        ),
                    )
                    for index in track.indices
                ),
            )
            for track in sheet.tracks
        ),
    )
