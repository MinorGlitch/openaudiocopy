"""The application refuses collisions and competing lifecycle mutations early."""

from pathlib import Path
from typing import Never

import pytest
from core.test_selected_extraction import indexed_drive, interval
from outputs.helpers import image_drive

from openaudiocopy.application.extraction_tasks.service import ExtractionTasks
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, JobProgress
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.playlist import PlaylistSettings
from openaudiocopy.core.planning.plan import make_plan


@pytest.mark.parametrize("operation", ["discard", "reconcile", "close"])
def test_progress_observer_cannot_change_or_close_the_running_catalog(
    tmp_path: Path, operation: str
) -> None:
    drive = image_drive()
    plan = make_plan(drive.info, drive.layout, [1], {}, tmp_path)
    tasks = ExtractionTasks(tmp_path / "state")
    refusals = []

    def observe(event: JobProgress) -> None:
        if event.phase != JobPhase.READING:
            return
        try:
            if operation == "discard":
                tasks.discard(plan.job_id, CancellationToken())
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


@pytest.mark.parametrize("filename", ["Range.flac", "Range - flac.m3u8"])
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
            assert collision.readlink() == tmp_path / "absent"
        else:
            assert collision.read_bytes() == b"Existing user output"
    finally:
        tasks.close()
