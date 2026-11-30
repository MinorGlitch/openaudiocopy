"""Durable extraction through the ordinary virtual-drive and output paths."""

import subprocess
import sys
import wave
from pathlib import Path

import pytest
from small_disc import LOW, PCM, drive

from openaudiocopy.application.extraction_tasks.model import TaskStatus
from openaudiocopy.application.extraction_tasks.service import ExtractionTasks
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, JobProgress
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.recovery import ReadMode
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan


@pytest.mark.parametrize("operation", list(ExtractionOperation))
def test_durable_extraction_uses_the_normal_pipeline(
    tmp_path: Path, operation: ExtractionOperation
) -> None:
    source = drive()
    output = tmp_path / "outputs"
    output.mkdir()
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        output,
        ExtractionSettings(read_mode=ReadMode.SECURE, secure=LOW),
        operation=operation,
    )
    service = ExtractionTasks(tmp_path / "state")
    try:
        result = service.start(plan, source, CancellationToken(), lambda _: None)
        assert result.phase == JobPhase.COMPLETED, result.failure
        assert not service.store.pending()
        assert not list(output.glob(".oac-extraction-*"))
        if operation.writes_audio:
            with wave.open(str(result.outputs[0].path)) as stream:
                assert stream.readframes(stream.getnframes()) == PCM
    finally:
        service.close()


def test_pending_cleanup_finishes_on_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = drive()
    output = tmp_path / "outputs"
    output.mkdir()
    plan = make_plan(source.info, source.layout, [1], {}, output)
    tasks = ExtractionTasks(tmp_path / "state")

    def refuse_cleanup(*_args: object) -> None:
        raise OSError("Output volume temporarily unavailable")

    try:
        with monkeypatch.context() as patch:
            patch.setattr(tasks, "_cleanup", refuse_cleanup)
            result = tasks.start(plan, source, CancellationToken(), lambda _: None)
        assert result.phase == JobPhase.COMPLETED
    finally:
        tasks.close()

    tasks = ExtractionTasks(tmp_path / "state")
    try:
        task = tasks.store.load(plan.job_id)
        assert task.status == TaskStatus.CLEANING and task.can_finish
        assert task.working.is_dir()
        finished = tasks.resume(plan.job_id, CancellationToken(), lambda _: None)
        assert finished == result
        assert not task.working.exists()
        assert not tasks.store.has_pending()
    finally:
        tasks.close()


@pytest.mark.parametrize("point", ("publication", "linked", "cleanup"))
def test_forced_process_termination_after_reading_can_finish(
    tmp_path: Path, point: str
) -> None:
    child = subprocess.run(
        [
            sys.executable,
            str(Path(__file__).with_name("restart_child.py")),
            str(tmp_path),
            point,
        ],
        capture_output=True,
        text=True,
    )
    assert child.returncode == 23, child.stdout + child.stderr
    identifier = (tmp_path / "id").read_text()
    tasks = ExtractionTasks(tmp_path / "state")
    try:
        tasks.reconcile(CancellationToken())
        task = tasks.store.load(identifier)
        if tasks.store.pending():
            result = tasks.resume(identifier, CancellationToken(), lambda _: None)
        else:
            result = task.result
        assert result is not None
        assert result.phase == JobPhase.COMPLETED, result.failure
        assert not tasks.store.pending()
        with wave.open(str(result.outputs[0].path)) as audio:
            assert audio.readframes(audio.getnframes()) == PCM
        assert len(result.tracks[0].passes) == 2
    finally:
        tasks.close()


def test_forced_process_termination_while_reading_cannot_be_resumed(
    tmp_path: Path,
) -> None:
    child = subprocess.run(
        [
            sys.executable,
            str(Path(__file__).with_name("restart_child.py")),
            str(tmp_path),
            "reading",
        ],
        capture_output=True,
        text=True,
    )
    assert child.returncode == 23, child.stdout + child.stderr
    identifier = (tmp_path / "id").read_text()
    tasks = ExtractionTasks(tmp_path / "state")
    try:
        tasks.reconcile(CancellationToken())
        (task,) = tasks.store.pending()
        assert task.identifier == identifier
        assert task.status == TaskStatus.READING
        assert task.result is None and not task.can_finish
        with pytest.raises(ValueError, match="extract the disc again"):
            tasks.resume(identifier, CancellationToken(), lambda _: None)
        assert tasks.store.load(identifier) == task
        assert task.working.is_dir()

        tasks.discard(identifier)
        assert not task.working.exists()
        assert not tasks.store.pending()
        assert not list((tmp_path / "outputs").iterdir())
    finally:
        tasks.close()


def test_cancelled_reading_keeps_results_but_cannot_be_resumed(tmp_path: Path) -> None:
    source = drive()
    output = tmp_path / "outputs"
    output.mkdir()
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        output,
        ExtractionSettings(read_mode=ReadMode.SECURE, secure=LOW),
        operation=ExtractionOperation.TEST_COPY,
    )
    token = CancellationToken()

    def progress(event: JobProgress) -> None:
        if event.phase == JobPhase.READING and event.track_done:
            token.cancel()

    tasks = ExtractionTasks(tmp_path / "state")
    try:
        cancelled = tasks.start(plan, source, token, progress)
        assert cancelled.phase == JobPhase.CANCELLED
    finally:
        tasks.close()

    tasks = ExtractionTasks(tmp_path / "state")
    try:
        tasks.reconcile(CancellationToken())
        (task,) = tasks.store.pending()
        assert task.status == TaskStatus.STOPPED and not task.can_finish
        assert task.result == cancelled
        with pytest.raises(ValueError, match="extract the disc again"):
            tasks.resume(plan.job_id, CancellationToken(), lambda _: None)

        tasks.discard(plan.job_id)
        assert not task.working.exists()
        assert not tasks.store.pending()
    finally:
        tasks.close()
