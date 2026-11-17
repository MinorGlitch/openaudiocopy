"""Saved jobs keep the virtual workspace and its frozen services offline."""

import wave
from pathlib import Path

import pytest

from openaudiocopy.application.extraction_tasks.service import ExtractionTasks
from openaudiocopy.application.layout import discover_drive_layout
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.playlist import PlaylistSettings
from openaudiocopy.core.models.recovery import ReadMode, RecoveryQuality, SecureSettings
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.demo.audio import AlbumPcm
from openaudiocopy.demo.catalog import ALBUMS, Scenario
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.resources import FetchMode


@pytest.mark.parametrize(
    "scenario",
    (
        Scenario.RETRY_REQUIRED,
        Scenario.DATABASE_CONFIRM,
        Scenario.DATABASE_REPAIR,
        Scenario.BIT_RECOVERY,
    ),
)
def test_virtual_recovery_survives_closing_the_extraction_catalog(
    tmp_path: Path, scenario: Scenario
) -> None:
    workspace = open_workspace(tmp_path / "virtual", ALBUMS[1], scenario)
    workspace.backend.fast = True
    token = CancellationToken()
    layout = discover_drive_layout(workspace.drive, token).layout
    drive = workspace.drive.with_layout(layout)
    ar = AccurateRipProvider(workspace.resources)
    ctdb = CTDBProvider(workspace.resources)
    destination = tmp_path / "output"
    destination.mkdir()
    plan = make_plan(
        drive.info,
        layout,
        [t.number for t in layout.tracks],
        {},
        destination,
        ExtractionSettings(
            read_mode=ReadMode.SECURE,
            secure=SecureSettings(
                quality=RecoveryQuality.MEDIUM,
                use_c2=scenario != Scenario.BIT_RECOVERY,
            ),
            use_ctdb=scenario != Scenario.BIT_RECOVERY,
            allow_ctdb_repair=scenario != Scenario.BIT_RECOVERY,
        ),
        playlist=PlaylistSettings(enabled=True),
    )
    tasks = ExtractionTasks(tmp_path / "virtual" / "jobs")
    try:
        result = tasks.start(
            plan, drive, token, lambda _: None, ar, FetchMode.OFFLINE, ctdb
        )
        assert result.phase == JobPhase.FAILED
    finally:
        tasks.close()
    tasks = ExtractionTasks(tmp_path / "virtual" / "jobs")
    try:
        if scenario == Scenario.RETRY_REQUIRED:
            result = tasks.resume(
                plan.job_id,
                drive,
                token,
                lambda _: None,
                ar,
                FetchMode.OFFLINE,
                ctdb,
                quality=RecoveryQuality.HIGH,
            )
            assert result.phase == JobPhase.COMPLETED, result.failure
        else:
            result = tasks.recover(
                plan.job_id,
                drive,
                token,
                lambda _: None,
                accuraterip=ar,
                ctdb=ctdb,
                mode=FetchMode.OFFLINE,
            )
            assert result.database_recovery[-1].completed, result.database_recovery[
                -1
            ].detail
        assert len(result.outputs) == len(layout.tracks)
        if scenario == Scenario.BIT_RECOVERY:
            assert result.database_recovery[-1].method == "AccurateRip"
            source = AlbumPcm(ALBUMS[1].layout)
            for item in result.outputs:
                with wave.open(str(item.path)) as audio:
                    pcm = audio.readframes(audio.getnframes())
                expected = b"".join(
                    source.read(track.audio.output.start, track.audio.output.frames)
                    for track in plan.tracks
                    if track.source.number in item.track_numbers
                )
                assert pcm == expected
        assert len(result.playlists) == 1 and result.playlists[0].is_file()
        assert result.playlists[0].is_relative_to(plan.output_directory)
        saved = tasks.store.load(plan.job_id).result
        assert saved is not None and saved.playlists == result.playlists
        assert not tasks.store.pending()
    finally:
        tasks.close()
