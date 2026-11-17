"""The later-pass scenario uses ordinary secure extraction with no database."""

import hashlib
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, JobProgress
from openaudiocopy.core.jobs.progress import ExtractionProgress
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.recovery import ReadMode, SecureSettings
from openaudiocopy.core.models.units import SectorCount
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.demo.audio import AlbumPcm
from openaudiocopy.demo.catalog import Scenario, album_by_key
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.external.http import HttpxTransport


def test_virtual_workspace_revisits_damage_without_network_or_reference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAUDIOCOPY_VIRTUAL_FAST", "1")

    def forbidden(*_args: object, **_kwargs: object) -> None:
        pytest.fail("Recovery attempted a live network request")

    monkeypatch.setattr(HttpxTransport, "send", forbidden)
    album = album_by_key("quick")
    workspace = open_workspace(tmp_path / "workspace", album, Scenario.REVISIT)
    output = tmp_path / "output"
    output.mkdir()
    plan = make_plan(
        workspace.drive.info,
        workspace.drive.layout,
        [1],
        {},
        output,
        ExtractionSettings(
            read_mode=ReadMode.SECURE,
            read_sectors=SectorCount(1),
            secure=SecureSettings(use_c2=True),
            use_accuraterip=False,
            use_ctdb=False,
        ),
        operation=ExtractionOperation.TEST,
    )
    visited = []

    def progress(event: JobProgress) -> None:
        if event.recovery is not None:
            visited.append((event.recovery.source.start, event.recovery.attempt))

    result = ExtractionJob(
        plan, workspace.drive, CancellationToken(), ExtractionProgress(plan, progress)
    ).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    read = result.tracks[0].passes[0]
    assert read.digest is not None
    track = plan.tracks[0].audio.output
    expected = AlbumPcm(album.layout).read(track.start, track.frames)
    assert read.digest.sha256 == hashlib.sha256(expected).hexdigest()
    target = (album.layout.tracks[0].start + 90) * 588
    revisited = [
        index
        for index, (start, attempt) in enumerate(visited)
        if start == target and attempt > 16
    ]
    assert revisited
    assert any(start > target for start, _ in visited[: revisited[0]])
