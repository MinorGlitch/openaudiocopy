"""Save a planned CUE independently of whether its audio files exist yet."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.output import CueSheet
from openaudiocopy.outputs.cue import write_cue
from openaudiocopy.outputs.publication import publish_files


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
