"""Save a planned CUE independently of whether its audio files exist yet."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.output import CueSheet
from openaudiocopy.core.planning.plan import ExtractionPlan
from openaudiocopy.encoding.cue_sheets import preset_cue_sheet
from openaudiocopy.outputs.cue import write_cue
from openaudiocopy.outputs.publication import publish_files

# A sheet and the folder its audio files are in, relative to the album's
# folder: "" for WAV files, the preset's identifier for encoded ones.
type StandaloneCue = tuple[CueSheet, str]


def standalone_cue_sheets(plan: ExtractionPlan) -> tuple[StandaloneCue, ...]:
    """The sheets for the files the plan's extraction writes.

    The WAV files are described when they are kept, then each preset's files.
    """
    sheets: list[StandaloneCue] = []
    if not plan.encodings or plan.keep_wave:
        sheets.extend((sheet, "") for sheet in plan.output.cue_sheets)
    for preset in plan.encodings:
        sheets.extend(
            (preset_cue_sheet(sheet, preset), preset.identifier)
            for sheet in plan.output.cue_sheets
        )
    return tuple(sheets)


def save_cue(
    sheet: CueSheet,
    destination: Path,
    cancel: CancellationToken,
    *,
    overwrite: bool = False,
) -> Path:
    cancel.check()
    if not destination.is_absolute() or not destination.parent.is_dir():
        raise ValueError("Choose a CUE filename in an existing directory")

    with TemporaryDirectory(
        prefix=".openaudiocopy-cue-", dir=destination.parent
    ) as temporary:
        staged = Path(temporary) / "sheet.cue"
        write_cue(sheet, staged, cancel)
        cancel.check()
        if overwrite:
            # Save As has confirmed replacement. Commit only the complete sheet;
            # cancellation before this point leaves the previous file untouched.
            os.replace(staged, destination)
        else:
            publish_files(((staged, destination),), cancel)
    return destination
