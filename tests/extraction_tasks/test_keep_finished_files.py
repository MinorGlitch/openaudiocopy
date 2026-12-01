"""A stopped extraction can give up its encoding and keep what is finished."""

from pathlib import Path
from typing import Never

import pytest
from support.builders import plan_for
from support.outputs import image_drive

from openaudiocopy.application.extraction_tasks.model import TaskStatus
from openaudiocopy.application.extraction_tasks.service import ExtractionTasks
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.encoding.flac import FlacAdapter


def unavailable(*_args: object, **_kwargs: object) -> Never:
    raise OSError("Encoder temporarily unavailable")


def test_kept_wave_files_are_published_and_the_rest_is_given_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drive = image_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        encodings=(OutputPreset(),),
        keep_wave=True,
    )
    monkeypatch.setattr(FlacAdapter, "encode", unavailable)
    tasks = ExtractionTasks(tmp_path / "state")
    try:
        stopped = tasks.start(plan, drive, CancellationToken(), lambda _: None)
        assert stopped.phase == JobPhase.FAILED
        assert tasks.store.load(plan.job_id).awaits_encoding
        assert not [p for p in plan.output_directory.iterdir() if p.is_file()]
        working = tasks.store.load(plan.job_id).working
        finished = {
            output.path.name: output.path.read_bytes() for output in stopped.outputs
        }
        assert len(finished) == 2

        kept = tasks.keep(plan.job_id, CancellationToken(), lambda _: None)

        assert kept.phase == JobPhase.FAILED
        assert kept.directory == plan.output_directory
        assert {
            output.path.name: output.path.read_bytes() for output in kept.outputs
        } == finished
        assert all(output.path.parent == kept.directory for output in kept.outputs)
        assert kept.log_path is not None and kept.log_path.is_file()
        assert not kept.encoding_tasks and not kept.retained_audio
        assert not list(plan.output_directory.rglob("*.flac"))

        saved = tasks.store.load(plan.job_id)
        assert saved.status == TaskStatus.COMPLETE and not saved.can_finish
        assert not working.exists()
        with pytest.raises(ValueError, match="cannot be resumed"):
            tasks.resume(plan.job_id, CancellationToken(), lambda _: None)
    finally:
        tasks.close()


def test_only_an_extraction_that_awaits_encoding_can_be_kept(tmp_path: Path) -> None:
    drive = image_drive()
    plan = plan_for(drive, [1], tmp_path)
    tasks = ExtractionTasks(tmp_path / "state")
    try:
        completed = tasks.start(plan, drive, CancellationToken(), lambda _: None)
        assert completed.phase == JobPhase.COMPLETED

        with pytest.raises(ValueError, match="no finished files to keep"):
            tasks.keep(plan.job_id, CancellationToken(), lambda _: None)
    finally:
        tasks.close()
