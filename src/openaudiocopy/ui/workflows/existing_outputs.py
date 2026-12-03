"""Ask before overwriting files an extraction would write, as EAC can.

With "Ask before overwriting files" set, each existing file is offered with
EAC's question. A file to overwrite is moved to the system trash before
reading starts, so the earlier copy can still be recovered; a file to keep
leaves its tracks out of the extraction.
"""

from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QFile
from PySide6.QtWidgets import QMessageBox, QWidget

from openaudiocopy.core.planning.plan import ExtractionPlan

Answer = QMessageBox.StandardButton
NOT_STARTED = "Extraction not started: the existing files were kept."


class ExtractionNotStarted(Exception):
    """The user kept existing files, so the extraction has nothing to do."""


@dataclass(frozen=True, slots=True)
class ExistingFiles:
    # Files to move to the trash before reading.
    replaced: tuple[Path, ...]
    # Tracks left out because their existing files stay.
    kept: frozenset[int]


def overwrite_answer(parent: QWidget, path: Path) -> Answer:
    """EAC's question for one existing file."""
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Warning)
    box.setWindowTitle("File already exists")
    box.setText(f"File already exists!\n\n{path}")
    box.setInformativeText("Overwrite file with new content?")
    box.setStandardButtons(Answer.Yes | Answer.YesToAll | Answer.No | Answer.NoToAll)
    box.setDefaultButton(Answer.No)
    box.setEscapeButton(Answer.Cancel)
    return Answer(box.exec())


def ask_about_existing(parent: QWidget, plan: ExtractionPlan) -> ExistingFiles | None:
    """Ask about each existing file; None when the extraction should not start.

    Keeping a CUE sheet or playlist means the extraction cannot write it, so
    nothing is started. Closing the question also starts nothing.
    """
    existing = [
        (path, tracks)
        for relative, tracks in plan.planned_outputs()
        if (path := plan.destination / relative).is_symlink() or path.is_file()
    ]
    replaced: list[tuple[Path, tuple[int, ...]]] = []
    kept: set[int] = set()
    for_all: Answer | None = None
    for path, tracks in existing:
        if tracks and kept.issuperset(tracks):
            # A track already kept for another of its files.
            continue
        answer = for_all or overwrite_answer(parent, path)
        if answer in (Answer.YesToAll, Answer.NoToAll):
            for_all = answer
        if answer in (Answer.Yes, Answer.YesToAll):
            replaced.append((path, tracks))
        elif answer in (Answer.No, Answer.NoToAll) and tracks:
            kept.update(tracks)
        else:
            return None

    # A file is replaced only when its tracks are still read.
    return ExistingFiles(
        replaced=tuple(path for path, tracks in replaced if not kept & set(tracks)),
        kept=frozenset(kept),
    )


def move_to_trash(path: Path) -> None:
    moved, _location = QFile.moveToTrash(str(path))
    if not moved:
        raise ValueError(f"Could not move {path.name} to the trash")


def replace_existing(paths: tuple[Path, ...]) -> None:
    """Make way for the new files; the earlier ones stay in the trash."""
    for path in paths:
        move_to_trash(path)
