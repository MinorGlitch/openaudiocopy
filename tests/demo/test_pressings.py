"""The ordinary hardware and provider paths expose other pressings offline."""

import wave
from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

from openaudiocopy.application.extraction import extract
from openaudiocopy.application.layout import discover_drive_layout
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.units import SampleFrameCount, SampleFramePosition
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.core.verification.accuraterip.disc import disc_id
from openaudiocopy.demo.audio import AlbumPcm
from openaudiocopy.demo.catalog import ALBUMS, Album, Scenario
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.http import HttpxTransport
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.ui.workflows.virtual_disc import VirtualDiscDialog


def test_new_pressing_condition_does_not_change_default_disc(qtbot: QtBot) -> None:
    dialog = VirtualDiscDialog()
    qtbot.addWidget(dialog)
    assert dialog.scenario.currentData() == Scenario.CLEAN.name
    assert dialog.scenario.findData(Scenario.OTHER_PRESSING.name) >= 0


@pytest.mark.parametrize("album", ALBUMS, ids=lambda album: album.key)
def test_other_pressings_are_available_for_every_virtual_album(
    tmp_path: Path, album: Album, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("Virtual request contacted the public network")

    monkeypatch.setattr(HttpxTransport, "send", forbidden)
    monkeypatch.setenv("OPENAUDIOCOPY_VIRTUAL_FAST", "1")
    workspace = open_workspace(tmp_path / "workspace", album, Scenario.OTHER_PRESSING)
    token = CancellationToken()
    drive = workspace.drive.with_layout(
        discover_drive_layout(workspace.drive, token).layout
    )
    provider = AccurateRipProvider(workspace.resources)
    snapshot = provider.lookup(disc_id(drive.layout), token, FetchMode.OFFLINE)
    assert snapshot.database is not None
    assert snapshot.database.matching_blocks == 2
    assert all(
        {r.confidence for r in records} == {7, 12}
        for records in snapshot.database.tracks
    )
    if album.key != "quick":
        return

    plan = make_plan(
        drive.info,
        drive.layout,
        [2],
        {},
        tmp_path,
        ExtractionSettings(use_ctdb=False),
    )
    result = extract(plan, drive, token, lambda _: None, provider, FetchMode.OFFLINE)
    assert result.phase == JobPhase.COMPLETED
    search = result.tracks[0].accuraterip.pressings
    assert search is not None and search.complete
    assert [(m.offset_frames, m.confidence) for m in search.matches] == [
        (-113, 7),
        (47, 12),
    ]
    assert plan.settings.read_offset_frames == 0
    with wave.open(str(result.outputs[0].path), "rb") as audio:
        rendered = audio.readframes(audio.getnframes())
    span = plan.tracks[0].audio.output
    assert rendered == AlbumPcm(album.layout).read(
        SampleFramePosition(span.start), SampleFrameCount(span.frames)
    )
