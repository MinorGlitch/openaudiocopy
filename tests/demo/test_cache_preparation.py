"""The virtual workspace uses ordinary cache-failure recovery offline."""

import logging
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.secure.reader import SecureReader
from openaudiocopy.core.models.recovery import RecoveryStatus, SecureSettings
from openaudiocopy.core.models.units import (
    SampleFrameCount,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.demo.audio import AlbumPcm
from openaudiocopy.demo.catalog import Scenario, album_by_key
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.devices.hardware.capabilities import CacheMethod, CacheRule


def test_damaged_clearing_window_does_not_inflate_clean_audio_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAUDIOCOPY_VIRTUAL_FAST", "1")
    workspace = open_workspace(
        tmp_path / "workspace", album_by_key("quick"), Scenario.UNREADABLE
    )
    drive = workspace.drive.with_cache_rule(
        CacheRule(CacheMethod.DISPLACE, SectorCount(32))
    )
    cancel = CancellationToken()
    with drive.open(drive.layout.media_id) as session:
        reader = SecureReader(
            session,
            drive.info,
            SampleRange(
                SampleFramePosition(0),
                SampleFramePosition(drive.layout.lead_out * 588),
            ),
            SecureSettings(align_reads=False),
        )
        result = reader.read(SectorAddress(380), SectorCount(8), cancel)

    expected = AlbumPcm(workspace.album.layout).read(
        SampleFramePosition(380 * 588), SampleFrameCount(8 * 588)
    )
    assert result.pcm == expected
    assert reader.report.cache_read_errors == 1
    assert reader.report.read_errors == 1
    assert reader.report.status == RecoveryStatus.CONSISTENT
    assert reader.report.recovered_ranges == ()


def test_virtual_recovery_reuses_successful_clearing_location(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("OPENAUDIOCOPY_VIRTUAL_FAST", "1")
    caplog.set_level(logging.DEBUG, logger="openaudiocopy.devices.hardware.acquisition")
    workspace = open_workspace(
        tmp_path / "workspace", album_by_key("quick"), Scenario.UNREADABLE
    )
    drive = workspace.drive.with_cache_rule(
        CacheRule(CacheMethod.DISPLACE, SectorCount(32))
    )
    cancel = CancellationToken()
    with drive.open(drive.layout.media_id) as session:
        reader = SecureReader(
            session,
            drive.info,
            SampleRange(
                SampleFramePosition(0),
                SampleFramePosition(drive.layout.lead_out * 588),
            ),
            SecureSettings(align_reads=False),
        )
        for target in (380, 420):
            result = reader.read(SectorAddress(target), SectorCount(8), cancel)
            assert result.pcm == AlbumPcm(workspace.album.layout).read(
                SampleFramePosition(target * 588), SampleFrameCount(8 * 588)
            )

    plans = [
        r for r in caplog.records if getattr(r, "read_event", None) == "cache_plan"
    ]
    assert plans[-1].__dict__["known_readable_window"]
    assert {r.__dict__["start_sector"] for r in plans[-2:]} == {347}
    assert plans[-1].__dict__["sector_count"] == 32
    assert reader.report.cache_read_errors == 1
    assert reader.report.nonfresh_reads == 0


def test_virtual_recovery_keeps_older_readable_audio_away_from_damaged_windows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("OPENAUDIOCOPY_VIRTUAL_FAST", "1")
    caplog.set_level(logging.DEBUG, logger="openaudiocopy.devices.hardware.acquisition")
    workspace = open_workspace(
        tmp_path / "workspace", album_by_key("quick"), Scenario.SPEED_RECURRING
    )
    drive = workspace.drive.with_cache_rule(
        CacheRule(CacheMethod.DISPLACE, SectorCount(512))
    )
    cancel = CancellationToken()
    with drive.open(drive.layout.media_id) as session:
        # Learn a complete healthy area through the ordinary session first.
        session.read(SectorAddress(1400), SectorCount(1), cancel, bypass_cache=True)
        reader = SecureReader(
            session,
            drive.info,
            SampleRange(
                SampleFramePosition(0),
                SampleFramePosition(drive.layout.lead_out * 588),
            ),
            SecureSettings(align_reads=False),
        )
        # The nearest windows contain the scenario's unreadable sectors 390
        # and 1290. The older complete area remains available after failure.
        result = reader.read(SectorAddress(900), SectorCount(8), cancel)

    assert result.pcm == AlbumPcm(workspace.album.layout).read(
        SampleFramePosition(900 * 588), SampleFrameCount(8 * 588)
    )
    assert reader.report.cache_read_errors == 1
    assert reader.report.nonfresh_reads == 0
    plans = [
        r.__dict__
        for r in caplog.records
        if getattr(r, "read_event", None) == "cache_plan"
    ]
    assert all(plan["clearing_commands"] == 8 for plan in plans)
    assert plans[-1]["known_readable_window"]
    assert plans[-1]["start_sector"] == 1401
