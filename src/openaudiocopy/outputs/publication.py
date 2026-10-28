"""No-overwrite publication of complete related files on one filesystem."""

import os
from pathlib import Path

from openaudiocopy.core.control import CancellationToken


def publish_files(
    files: tuple[tuple[Path, Path], ...], cancel: CancellationToken
) -> tuple[Path, ...]:
    published: list[tuple[Path, Path]] = []
    try:
        for source, destination in files:
            cancel.check()
            os.link(source, destination)
            published.append((source, destination))
        cancel.check()
    except BaseException:
        for source, destination in reversed(published):
            if destination.exists() and source.samefile(destination):
                destination.unlink()
        raise
    return tuple(destination for _, destination in published)
