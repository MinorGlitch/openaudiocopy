"""Public output collisions are refused before reading into a private attempt."""

from pathlib import Path
from typing import Never

import pytest
from support.indexed_disc import indexed_drive, interval

from openaudiocopy.application.extraction_tasks.service import ExtractionTasks
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.playlist import PlaylistSettings
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.encoding.planning import extraction_encoding
from openaudiocopy.encoding.playlist import plan_playlist


@pytest.mark.parametrize("kind", ["first", "second", "playlist"])
@pytest.mark.parametrize("symlink", [False, True])
def test_encoded_range_collision_refused_before_opening_drive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, symlink: bool
) -> None:
    drive = indexed_drive()
    presets = (OutputPreset(), OutputPreset(identifier="second", folder="Second"))
    plan = make_plan(
        drive.info,
        drive.layout,
        [],
        {},
        tmp_path,
        output_mode=OutputMode.RANGE,
        selection=interval(0, 1),
        encodings=presets,
        playlist=PlaylistSettings(enabled=True),
    )
    second = plan.output_sets[1]
    if kind == "playlist":
        existing = plan_playlist(
            extraction_encoding(plan), plan.destination, second
        ).destination
    else:
        output = plan.output_sets[0] if kind == "first" else second
        existing = output.destination(plan.destination, plan.output.files[0].filename)
    existing.parent.mkdir(parents=True, exist_ok=True)
    if symlink:
        existing.symlink_to(tmp_path / "missing")
    else:
        existing.write_bytes(b"Existing user output")

    def no_reads(*_args: object, **_kwargs: object) -> Never:
        pytest.fail("Output collision must be refused before opening the drive")

    monkeypatch.setattr(drive, "open", no_reads)
    tasks = ExtractionTasks(tmp_path / "state")
    try:
        with pytest.raises(FileExistsError):
            tasks.start(plan, drive, CancellationToken(), lambda _: None)
        assert not tasks.store.pending()
        assert not tuple(tmp_path.glob(".oac-extraction-*"))
        if symlink:
            assert existing.is_symlink()
        else:
            assert existing.read_bytes() == b"Existing user output"
    finally:
        tasks.close()
