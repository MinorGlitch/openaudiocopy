"""All recovery choices run offline through the ordinary virtual drive and services."""

import wave
from pathlib import Path

import pytest
from recovery.jobs import recover_job, resume_job

from openaudiocopy.application.extraction import extract
from openaudiocopy.application.layout import discover_drive_layout
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.recovery import ReadMode, RecoveryQuality, SecureSettings
from openaudiocopy.core.models.units import SampleFrameCount, SampleFramePosition
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.demo.audio import AlbumPcm
from openaudiocopy.demo.catalog import ALBUMS, Scenario
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.resources import FetchMode


@pytest.mark.parametrize(
    "scenario",
    (Scenario.RETRY_REQUIRED, Scenario.DATABASE_CONFIRM, Scenario.DATABASE_REPAIR),
)
def test_virtual_recovery_uses_frozen_responses(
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
            secure=SecureSettings(quality=RecoveryQuality.MEDIUM, use_c2=True),
            use_ctdb=True,
            allow_ctdb_repair=True,
        ),
    )
    previous = extract(
        plan, drive, token, lambda _: None, ar, FetchMode.OFFLINE, ctdb_provider=ctdb
    )
    assert previous.phase == JobPhase.FAILED and previous.saved_audio is not None
    if scenario == Scenario.RETRY_REQUIRED:
        result = resume_job(
            plan,
            drive,
            RecoveryQuality.HIGH,
            token,
            lambda _: None,
            accuraterip=ar,
            ctdb=ctdb,
        ).result
        assert result.phase == JobPhase.COMPLETED, result.failure
    else:
        result = recover_job(
            plan,
            drive,
            token,
            lambda _: None,
            accuraterip=ar,
            ctdb=ctdb,
            mode=FetchMode.OFFLINE,
        ).result
        record = result.database_recovery[-1]
        assert record.completed, record.detail
        assert record.method == (
            "CTDB" if scenario == Scenario.DATABASE_REPAIR else "AccurateRip"
        )
    assert len(result.outputs) == len(layout.tracks)
    expected = AlbumPcm(ALBUMS[1].layout)
    for file, output in zip(plan.output.files, result.outputs, strict=True):
        wanted = b"".join(
            expected.read(
                SampleFramePosition(span.source.start),
                SampleFrameCount(span.source.frames),
            )
            for span in file.spans
        )
        with wave.open(str(output.path)) as audio:
            assert audio.readframes(audio.getnframes()) == wanted
    assert workspace.backend.tray_locks == 0
