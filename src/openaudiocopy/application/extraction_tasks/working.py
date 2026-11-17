"""Initialize private working audio, including an interrupted empty-file creation."""

import os
import stat

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.saved_audio import SavedAudio
from openaudiocopy.core.planning.plan import ExtractionPlan
from openaudiocopy.outputs.saved_audio import SavedAudioStore, plan_key

from .model import ExtractionTask
from .validation import check_directory


def open_saved_audio(
    task: ExtractionTask, plan: ExtractionPlan, cancel: CancellationToken
) -> SavedAudioStore:
    if task.saved is not None:
        return SavedAudioStore.reopen(task.saved, plan, cancel)

    check_directory(task)
    folder = task.working / f".recovery-{plan.job_id}"
    if not folder.exists() and not folder.is_symlink():
        return SavedAudioStore.create(plan, task.working)

    # The catalog already owns the enclosing job directory. Before the first
    # saved index, only an empty folder/file can be left by initialization.
    if not stat.S_ISDIR(folder.lstat().st_mode):
        raise ValueError("The extraction audio folder was replaced")
    path = folder / "audio.pcm"
    entries = set(folder.iterdir())
    if entries not in (set(), {path}):
        raise ValueError("The extraction audio folder contains unrelated files")
    if not entries:
        with path.open("xb"):
            pass

    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size:
        raise ValueError("Unindexed extraction audio is not empty")
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        if (opened.st_dev, opened.st_ino, opened.st_size) != (
            info.st_dev,
            info.st_ino,
            0,
        ):
            raise ValueError("Extraction audio changed while opening")
    return SavedAudioStore(
        SavedAudio(
            path=path,
            device=info.st_dev,
            inode=info.st_ino,
            size=0,
            plan_key=plan_key(plan),
            blocks=(),
            work=(),
        )
    )
