"""Give complete files their final names without replacing anything."""

import os
from pathlib import Path

from openaudiocopy.core.control import CancellationToken


def place(source: Path, destination: Path) -> None:
    """Move a complete file to a name that nothing else holds.

    Both names are on one filesystem, so the move is a rename: the file
    appears whole or not at all, on every filesystem. Windows refuses a taken
    name by itself. Elsewhere a rename would replace it, so the name is
    checked first; a file that another program creates there in the moment
    between the check and the rename is lost.
    """
    if os.path.lexists(destination):
        raise FileExistsError(f"Output already exists: {destination}")
    os.rename(source, destination)


def take_back(source: Path, destination: Path) -> None:
    """Return a file that `place` moved to the name it was staged under."""
    if os.path.lexists(destination) and not os.path.lexists(source):
        os.rename(destination, source)


def publish_files(
    files: tuple[tuple[Path, Path], ...], cancel: CancellationToken
) -> tuple[Path, ...]:
    """Place related files together, or none of them."""
    placed: list[tuple[Path, Path]] = []
    try:
        for source, destination in files:
            cancel.check()
            place(source, destination)
            placed.append((source, destination))
        cancel.check()
    except BaseException:
        for source, destination in reversed(placed):
            take_back(source, destination)
        raise
    return tuple(destination for _, destination in placed)
