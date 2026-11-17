"""Killed-process fixture: no exception handlers or normal cleanup are allowed."""

import os
import sys
from pathlib import Path
from typing import NoReturn

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))

from core.test_secure_reader import LOW, drive

from openaudiocopy.application.extraction_tasks.model import ExtractionTask, TaskStatus
from openaudiocopy.application.extraction_tasks.service import ExtractionTasks
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.recovery import ReadMode
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan


def main() -> None:
    patch = pytest.MonkeyPatch()
    root, point = Path(sys.argv[1]), sys.argv[2]
    output = root / "outputs"
    output.mkdir()
    source = drive()
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        output,
        ExtractionSettings(read_mode=ReadMode.SECURE, secure=LOW),
        operation=ExtractionOperation.TEST_COPY,
    )
    (root / "id").write_text(plan.job_id)
    tasks = ExtractionTasks(root / "state")
    save = tasks.store.save

    def checkpoint(task: ExtractionTask) -> None:
        save(task)
        audio = task.saved
        stop = point == "publication" and task.status == TaskStatus.PUBLISHING
        if audio is not None:
            stop |= point == "issued" and any(
                a.attempts == 2 and len(a.observations) == 1 for a in audio.attempts
            )
            stop |= point == "observed" and any(
                len(a.observations) == 2 for a in audio.attempts
            )
            stop |= point == "accepted" and bool(audio.blocks)
        if stop:
            os._exit(23)

    patch.setattr(tasks.store, "save", checkpoint)
    if point == "linked":
        link = os.link

        def linked(src: str | Path, dst: str | Path) -> None:
            link(src, dst)
            if Path(dst).is_relative_to(plan.output_directory):
                os._exit(23)

        patch.setattr(os, "link", linked)
    if point == "cleanup":
        import shutil

        remove = shutil.rmtree

        def cleaned(path: str | Path, ignore_errors: bool = False) -> None:
            remove(path, ignore_errors=ignore_errors)
            if Path(path).name == f".oac-extraction-{plan.job_id}":
                os._exit(23)

        patch.setattr(shutil, "rmtree", cleaned)
    if point == "append":
        from openaudiocopy.outputs.saved_audio import SavedAudioStore

        def append(self: SavedAudioStore, data: bytes) -> NoReturn:
            assert self.appending is not None
            offset = self.snapshot().size
            self.appending(self.snapshot(), offset + len(data))
            with self.snapshot().path.open("ab") as stream:
                stream.write(data[: len(data) // 2])
                stream.flush()
                os.fsync(stream.fileno())
            os._exit(23)

        patch.setattr(SavedAudioStore, "_append", append)
    tasks.start(plan, source, CancellationToken(), lambda _: None)
    raise AssertionError("The forced-stop checkpoint was not reached")


if __name__ == "__main__":
    main()
