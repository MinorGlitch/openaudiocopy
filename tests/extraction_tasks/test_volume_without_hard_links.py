"""A rip needs nothing from the filesystem beyond renaming files."""

import errno
import os
from pathlib import Path
from typing import Never

import pytest
from support.outputs import image_drive

from openaudiocopy.application.extraction_tasks.service import ExtractionTasks
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.planning.plan import make_plan


@pytest.fixture
def no_hard_links(monkeypatch: pytest.MonkeyPatch) -> None:
    """Answer every hard link as exFAT and FAT32 do."""

    def unsupported(*_args: object, **_kwargs: object) -> Never:
        raise PermissionError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(os, "link", unsupported)


@pytest.mark.usefixtures("no_hard_links")
@pytest.mark.parametrize("encodings", [(), (OutputPreset(),)], ids=["wave", "encoded"])
def test_a_rip_is_published_on_a_volume_without_hard_links(
    tmp_path: Path, encodings: tuple[OutputPreset, ...]
) -> None:
    drive = image_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        encodings=encodings,
        create_cue=True,
    )
    tasks = ExtractionTasks(tmp_path / "state")
    try:
        result = tasks.start(plan, drive, CancellationToken(), lambda _: None)

        assert result.phase == JobPhase.COMPLETED, result.failure
        assert result.directory == plan.output_directory
        assert len(result.outputs) == 2
        assert all(output.path.is_file() for output in result.outputs)
        assert all(path.is_file() for path in result.cue_sheets)
        assert (plan.output_directory / plan.manifest_filename).is_file()
        # Nothing of the working folder is left beside the album.
        assert not tuple(tmp_path.glob(".oac-extraction-*"))
    finally:
        tasks.close()
