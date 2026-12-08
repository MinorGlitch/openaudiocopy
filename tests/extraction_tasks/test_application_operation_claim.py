"""One application operation owns working audio through final publication."""

from pathlib import Path
from typing import Never

import pytest
from support.builders import plan_for
from support.indexed_disc import indexed_drive, interval
from support.outputs import image_drive

from openaudiocopy.application.extraction_tasks.service import ExtractionTasks
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, JobProgress
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.playlist import PlaylistSettings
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
                    tasks.discard(plan.job_id)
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
        result = tasks.resume(plan.job_id, CancellationToken(), progress)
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
    plan = plan_for(drive, [1], tmp_path)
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


@pytest.mark.parametrize("operation", ["discard", "reconcile", "close"])
def test_progress_observer_cannot_change_or_close_the_running_catalog(
    tmp_path: Path, operation: str
) -> None:
    drive = image_drive()
    plan = plan_for(drive, [1], tmp_path)
    tasks = ExtractionTasks(tmp_path / "state")
    refusals = []

    def observe(event: JobProgress) -> None:
        if event.phase != JobPhase.READING:
            return
        try:
            if operation == "discard":
                tasks.discard(plan.job_id)
            elif operation == "reconcile":
                tasks.reconcile(CancellationToken())
            else:
                tasks.close()
        except RuntimeError as error:
            refusals.append(str(error))

    try:
        result = tasks.start(plan, drive, CancellationToken(), observe)
        assert refusals and set(refusals) == {
            "An extraction operation is already running"
        }
        assert result.phase == JobPhase.COMPLETED, result.failure
        assert result.outputs and all(
            output.path.is_file() for output in result.outputs
        )
        assert tasks.store.load(plan.job_id).result == result
    finally:
        tasks.close()


@pytest.mark.parametrize("filename", ["Range.flac", "Range.m3u8"])
@pytest.mark.parametrize("symlink", [False, True])
def test_range_preflight_refuses_encoded_files_and_playlists_before_drive_reads(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    filename: str,
    symlink: bool,
) -> None:
    drive = indexed_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [],
        {},
        tmp_path,
        output_mode=OutputMode.RANGE,
        selection=interval(0, 1),
        encodings=(OutputPreset(),),
        playlist=PlaylistSettings(enabled=True),
    )
    collision = tmp_path / filename
    if symlink:
        collision.symlink_to(tmp_path / "absent")
    else:
        collision.write_bytes(b"Existing user output")

    def no_reads(*_args: object, **_kwargs: object) -> Never:
        pytest.fail("Preflight must refuse the collision before opening the drive")

    monkeypatch.setattr(drive, "open", no_reads)
    tasks = ExtractionTasks(tmp_path / "state")
    try:
        with pytest.raises(FileExistsError):
            tasks.start(plan, drive, CancellationToken(), lambda _: None)
        assert tasks.store.pending() == ()
        assert not (tmp_path / f".oac-extraction-{plan.job_id}").exists()
        if symlink:
            assert collision.is_symlink()
            # Windows reports the target in its extended-length form.
            target = str(collision.readlink()).removeprefix("\\\\?\\")
            assert Path(target) == tmp_path / "absent"
        else:
            assert collision.read_bytes() == b"Existing user output"
    finally:
        tasks.close()
