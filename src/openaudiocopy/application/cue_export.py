"""Save a planned CUE independently of whether its audio files exist yet."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.output import CueSheet
from openaudiocopy.core.planning.output_paths import folder_sets
from openaudiocopy.core.planning.plan import ExtractionPlan
from openaudiocopy.encoding.cue_sheets import preset_cue_sheet
from openaudiocopy.outputs.cue import write_cue
from openaudiocopy.outputs.publication import publish_files

# A sheet and the folder of the audio files it names, relative to the chosen
# output folder.
type StandaloneCue = tuple[CueSheet, tuple[str, ...]]


def standalone_cue_sheets(plan: ExtractionPlan) -> tuple[StandaloneCue, ...]:
    """The sheets for the files the plan's extraction writes.

    Each folder has one sheet, naming the files of its first preset, as the
    extraction writes it. Without a preset, the sheet names the WAV files.
    """
    sheets: list[StandaloneCue] = []
    for item in folder_sets(plan.output_sets):
        for sheet in plan.output.cue_sheets:
            if item.preset is not None:
                sheet = preset_cue_sheet(sheet, item.preset)
            sheets.append((sheet, item.folder))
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
