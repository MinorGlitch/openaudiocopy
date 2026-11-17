"""One application operation owns working audio through final publication."""

from pathlib import Path
from typing import Never

import pytest
from outputs.helpers import image_drive

from openaudiocopy.application.extraction_tasks.service import ExtractionTasks
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, JobProgress
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.encoding.flac import FlacAdapter


@pytest.mark.parametrize("operation", ["discard", "reconcile", "close"])
def test_mutation_cannot_enter_encoding_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    drive = image_drive()
    plan = make_plan(
        drive.info, drive.layout, [1], {}, tmp_path, encodings=(OutputPreset(),)
    )
    tasks = ExtractionTasks(tmp_path / "state")
    rejected = []

    def unavailable(*_args: object, **_kwargs: object) -> Never:
        raise OSError("Unavailable")

    def progress(event: JobProgress) -> None:
        if event.phase == JobPhase.ENCODING:
            with pytest.raises(OSError, match="already open"):
                ExtractionTasks(tmp_path / "state")
            try:
                if operation == "discard":
                    tasks.discard(plan.job_id, CancellationToken())
                elif operation == "reconcile":
                    tasks.reconcile(CancellationToken())
                else:
                    tasks.close()
            except RuntimeError as error:
                rejected.append(str(error))

    try:
        with monkeypatch.context() as patch:
            patch.setattr(FlacAdapter, "encode", unavailable)
            first = tasks.start(plan, drive, CancellationToken(), lambda _: None)
        assert first.phase == JobPhase.FAILED
        result = tasks.resume(plan.job_id, None, CancellationToken(), progress)
        assert len(rejected) == 1
        assert "already running" in rejected[0]
        assert result.phase == JobPhase.COMPLETED, result.failure
        assert result.outputs[0].path.is_file()
    finally:
        tasks.close()


def test_reconcile_cannot_enter_current_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drive = image_drive()
    plan = make_plan(drive.info, drive.layout, [1], {}, tmp_path)
    tasks = ExtractionTasks(tmp_path / "state")
    original = tasks._journal.finish
    attempted = False
    rejected = []

    def finish(identifier: str, cancel: CancellationToken) -> None:
        nonlocal attempted
        if not attempted:
            attempted = True
            try:
                tasks.reconcile(CancellationToken())
            except RuntimeError as error:
                rejected.append(str(error))
        original(identifier, cancel)

    try:
        monkeypatch.setattr(tasks._journal, "finish", finish)
        result = tasks.start(plan, drive, CancellationToken(), lambda _: None)
        assert len(rejected) == 1
        assert "already running" in rejected[0]
        assert result.phase == JobPhase.COMPLETED, result.failure
        assert result.outputs[0].path.is_file()
    finally:
        tasks.close()


def test_catalog_excludes_second_service(tmp_path: Path) -> None:
    tasks = ExtractionTasks(tmp_path)
    try:
        with pytest.raises(OSError, match="already open"):
            ExtractionTasks(tmp_path)
    finally:
        tasks.close()
