"""Check that a task's working folder and published outputs are still its own."""

import stat

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.outputs.replacement import file_sha256

from .model import ExtractionTask, UnreadableExtraction


def check_directory(task: ExtractionTask | UnreadableExtraction) -> None:
    info = task.working.lstat()
    if not stat.S_ISDIR(info.st_mode) or (info.st_dev, info.st_ino) != (
        task.device,
        task.inode,
    ):
        raise ValueError("The extraction working folder was replaced")


def check_outputs(task: ExtractionTask, cancel: CancellationToken) -> None:
    for path, digest in task.published:
        cancel.check()
        if path.is_symlink() or file_sha256(path, cancel) != digest:
            raise ValueError(f"Completed output changed or is missing: {path.name}")
