"""Prepare checked copies, then publish the audio files and CUE references together."""

import os
import shutil
import tempfile
from contextlib import suppress
from pathlib import Path

from openaudiocopy.audiofiles.tagging.model import metadata_changed
from openaudiocopy.audiofiles.tagging.writer import write_tagged
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.outputs.replacement import (
    Removal,
    Replacement,
    RollbackError,
    file_sha256,
    replace_outputs,
)

from .model import FileChange, FileResult, TagPlan, TagResult
from .prepare import Progress, regular_file, validate_destinations


def stage_audio(
    change: FileChange, destination: Path, cancel: CancellationToken
) -> None:
    write_tagged(
        change.original.path,
        change.original.metadata,
        change.original.sha256,
        change.prepared,
        destination,
        cancel,
    )


def apply_changes(
    plan: TagPlan,
    cancel: CancellationToken,
    progress: Progress = lambda *_: None,
) -> TagResult:
    changed = tuple(
        item
        for item in plan.files
        if item.destination != item.original.path
        or metadata_changed(item.original.metadata, item.prepared)
    )
    if not changed and not plan.cues:
        return TagResult(
            tuple(
                FileResult(c.original.path, c.destination, "Unchanged")
                for c in plan.files
            ),
            "No changes",
        )
    work: Path | None = None
    retain = False
    created = []
    status = "Completed"
    error = cleanup_warning = ""
    try:
        validate_destinations(plan.files, plan.cues)
        originals = {c.original.path: c.original.sha256 for c in plan.files}
        for path, digest in originals.items():
            regular_file(path)
            if file_sha256(path, cancel) != digest:
                raise ValueError(f"File changed since review: {path.name}")
        work = Path(
            tempfile.mkdtemp(
                prefix=".oac-tags-", dir=plan.files[0].original.path.parent
            )
        )
        replacements = []
        for index, change in enumerate(changed):
            progress(
                f"Preparing file: {change.original.path.name}", index, len(changed)
            )
            staged = work / (str(index) + change.original.path.suffix)
            stage_audio(change, staged, cancel)
            replacements.append(
                Replacement(
                    staged, change.destination, originals.get(change.destination)
                )
            )
        for index, cue in enumerate(plan.cues):
            cancel.check()
            staged = work / f"cue-{index}.cue"
            staged.write_bytes(cue.data)
            os.chmod(staged, cue.path.stat().st_mode & 0o777)
            replacements.append(Replacement(staged, cue.path, cue.sha256))

        validate_destinations(plan.files, plan.cues)
        for item in replacements:
            missing = []
            parent = item.destination.parent
            while not parent.exists():
                missing.append(parent)
                parent = parent.parent
            for directory in reversed(missing):
                directory.mkdir()
                created.append(directory)
        destinations = {item.destination for item in replacements}
        removals = tuple(
            Removal(c.original.path, c.original.sha256)
            for c in changed
            if c.original.path not in destinations
        )
        progress("Applying reviewed changes", 0, 0)
        replace_outputs(tuple(replacements), work, cancel, removals=removals)
    except RollbackError as failure:
        retain = True
        status, error = "Needs attention", str(failure)
    except JobCancelled:
        status = "Cancelled"
    except Exception as failure:
        status, error = "Failed", str(failure)
    finally:
        if work is not None and not retain:
            try:
                shutil.rmtree(work)
            except OSError as failure:
                cleanup_warning = f"Could not remove temporary folder {work}: {failure}"
        if status != "Completed":
            for directory in reversed(created):
                # Never remove a directory that has since gained files.
                with suppress(OSError):
                    directory.rmdir()
    results = []
    for change in plan.files:
        if retain:
            file_status = "Needs attention"
        elif change in changed and status == "Completed":
            file_status = "Updated"
        else:
            file_status = "Unchanged"
        results.append(
            FileResult(change.original.path, change.destination, file_status)
        )
    return TagResult(tuple(results), status, error, cleanup_warning)
