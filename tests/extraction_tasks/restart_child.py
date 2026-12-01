"""Killed-process fixture: no exception handlers or normal cleanup are allowed."""

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))

from support.small_disc import LOW, drive

from openaudiocopy.application.extraction_tasks.model import ExtractionTask, TaskStatus
from openaudiocopy.application.extraction_tasks.service import ExtractionTasks
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, JobProgress
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.recovery import ReadMode
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.outputs import replacement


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
        if point == "publication" and task.status == TaskStatus.PUBLISHING:
            os._exit(23)

    def progress(event: JobProgress) -> None:
        if point == "reading" and event.phase == JobPhase.READING and event.track_done:
            os._exit(23)

    patch.setattr(tasks.store, "save", checkpoint)
    if point == "linked":
        place = replacement.place

        def placed(source: Path, destination: Path) -> None:
            place(source, destination)
            if destination.is_relative_to(plan.output_directory):
                os._exit(23)

        patch.setattr(replacement, "place", placed)
    if point == "cleanup":
        import shutil

        remove = shutil.rmtree

        def cleaned(path: str | Path, ignore_errors: bool = False) -> None:
            remove(path, ignore_errors=ignore_errors)
            if Path(path).name == f".oac-extraction-{plan.job_id}":
                os._exit(23)

        patch.setattr(shutil, "rmtree", cleaned)
    tasks.start(plan, source, CancellationToken(), progress)
    raise AssertionError("The forced-stop checkpoint was not reached")


if __name__ == "__main__":
    main()
