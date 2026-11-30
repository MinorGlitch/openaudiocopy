"""A rip goes into an album folder that is already there."""

from pathlib import Path
from typing import Never

import pytest
from outputs.helpers import image_drive

from openaudiocopy.application.extraction_tasks.service import ExtractionTasks
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, JobResult
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.naming import NamingSettings
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.output import AlbumMetadata
from openaudiocopy.core.planning.plan import ExtractionPlan, make_plan
from openaudiocopy.devices.virtual import VirtualDrive
from openaudiocopy.outputs.logfile import read_report
from openaudiocopy.outputs.manifest import album_rips

ALBUM = AlbumMetadata(title="Shared Album", performer="Fixture Artist")


def album_plan(
    drive: VirtualDrive,
    tracks: list[int],
    destination: Path,
    *,
    operation: ExtractionOperation = ExtractionOperation.COPY,
    encodings: tuple[OutputPreset, ...] = (),
) -> ExtractionPlan:
    return make_plan(
        drive.info,
        drive.layout,
        tracks,
        {},
        destination,
        album=ALBUM,
        naming=NamingSettings(folder="%albumartist% - %albumtitle%"),
        operation=operation,
        encodings=encodings,
    )


def rip(tasks: ExtractionTasks, plan: ExtractionPlan, drive: VirtualDrive) -> JobResult:
    result = tasks.start(plan, drive, CancellationToken(), lambda _: None)
    assert result.phase == JobPhase.COMPLETED, result.failure
    return result


def files(directory: Path) -> set[str]:
    return {
        str(path.relative_to(directory))
        for path in directory.rglob("*")
        if path.is_file()
    }


def test_a_copy_follows_a_test_run_of_the_same_album(tmp_path: Path) -> None:
    drive = image_drive()
    tasks = ExtractionTasks(tmp_path / "state")
    try:
        tested = rip(
            tasks,
            album_plan(drive, [1, 2], tmp_path, operation=ExtractionOperation.TEST),
            drive,
        )
        assert tested.directory is not None and not tested.outputs
        after_test = files(tested.directory)
        assert after_test

        copied = rip(tasks, album_plan(drive, [1, 2], tmp_path), drive)

        assert copied.directory == tested.directory
        assert len(copied.outputs) == 2
        assert all(output.path.is_file() for output in copied.outputs)
        # One log and one manifest, as EAC keeps one log per album; both
        # hold the Test run and the Copy.
        assert after_test == {
            "Fixture Artist - Shared Album.log",
            "Fixture Artist - Shared Album.json",
        }
        assert after_test < files(tested.directory)
        assert tested.log_path is not None and copied.log_path == tested.log_path
        reports = read_report(tested.log_path).split("-" * 60)
        assert len(reports) == 2
        rips = album_rips(
            (tested.directory / "Fixture Artist - Shared Album.json").read_bytes()
        )
        assert [rip["plan"]["operation"] for rip in rips] == ["Test", "Copy"]
    finally:
        tasks.close()


@pytest.mark.parametrize("encodings", [(), (OutputPreset(),)], ids=["wave", "encoded"])
def test_another_track_is_added_to_a_ripped_album(
    tmp_path: Path, encodings: tuple[OutputPreset, ...]
) -> None:
    drive = image_drive()
    tasks = ExtractionTasks(tmp_path / "state")
    try:
        first = rip(tasks, album_plan(drive, [1], tmp_path, encodings=encodings), drive)
        assert first.directory is not None
        kept = {
            name: (first.directory / name).read_bytes()
            for name in files(first.directory)
        }

        second = rip(
            tasks, album_plan(drive, [2], tmp_path, encodings=encodings), drive
        )

        assert second.directory == first.directory
        assert all(output.path.is_file() for output in second.outputs)
        # The album's log and manifest take the second rip; the rest is kept.
        log, manifest = (
            first.log_path,
            first.directory / "Fixture Artist - Shared Album.json",
        )
        assert log is not None and second.log_path == log
        for name, content in kept.items():
            current = (first.directory / name).read_bytes()
            if first.directory / name == log:
                assert current.startswith(content) and len(current) > len(content)
            elif first.directory / name != manifest:
                assert current == content, name
        rips = album_rips(manifest.read_bytes())
        assert [rip["plan"]["job_id"] for rip in rips] == [first.job_id, second.job_id]
        assert not {path.name for path in tmp_path.iterdir()} - {
            "state",
            first.directory.relative_to(tmp_path).parts[0],
        }
    finally:
        tasks.close()


def test_a_file_the_rip_would_write_is_refused_before_reading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drive = image_drive()
    tasks = ExtractionTasks(tmp_path / "state")
    try:
        first = rip(tasks, album_plan(drive, [1], tmp_path), drive)
        (output,) = first.outputs
        original = output.path.read_bytes()

        def no_reads(*_args: object, **_kwargs: object) -> Never:
            pytest.fail("The collision must be refused before opening the drive")

        monkeypatch.setattr(drive, "open", no_reads)
        with pytest.raises(FileExistsError, match=output.path.name):
            tasks.start(
                album_plan(drive, [1, 2], tmp_path),
                drive,
                CancellationToken(),
                lambda _: None,
            )

        assert output.path.read_bytes() == original
        assert not tuple(tmp_path.glob(".oac-extraction-*"))
    finally:
        tasks.close()
