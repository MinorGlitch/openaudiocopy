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
from openaudiocopy.devices.hardware.cache import SectorRead
from openaudiocopy.devices.hardware.capabilities import CacheMethod, CacheRule
from openaudiocopy.devices.hardware.session import HardwareSession


def test_failed_clearing_command_costs_clean_audio_no_read_command(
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
        result = reader.read(SectorAddress(420), SectorCount(8), cancel)
        assert isinstance(session, HardwareSession)
        failures = session._cache_planner.failures

    expected = AlbumPcm(workspace.album.layout).read(
        SampleFramePosition(420 * 588), SampleFrameCount(8 * 588)
    )
    assert result.pcm == expected

    # The first clearing window, sectors 388 to 419, holds unreadable sector
    # 390. The same acquisition clears the cache with the 32 sectors after
    # the block, so both ordinary reads are made and agree.
    assert failures == (SectorRead(SectorAddress(388), SectorCount(32)),)
    assert reader.report.read_errors == 0
    assert reader.report.read_commands == 2
    assert reader.report.nonfresh_reads == 0
    assert reader.report.status == RecoveryStatus.CONSISTENT
    assert reader.report.reread_ranges == ()
    assert reader.report.suspicious_ranges == ()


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
        for target in (420, 380):
            result = reader.read(SectorAddress(target), SectorCount(8), cancel)
            assert result.pcm == AlbumPcm(workspace.album.layout).read(
                SampleFramePosition(target * 588), SampleFrameCount(8 * 588)
            )

    plans = [
        r for r in caplog.records if getattr(r, "read_event", None) == "cache_plan"
    ]
    # The 32 sectors after the first block cleared the cache once the window
    # before it had failed. Only the second reading of the second block needs
    # clearing. It keeps using them, although the window before that block is
    # nearer and has not failed.
    assert [r.__dict__["start_sector"] for r in plans] == [388, 428, 428, 428]
    assert plans[-1].__dict__["known_readable_window"]
    assert plans[-1].__dict__["sector_count"] == 32
    assert reader.report.read_errors == 0
    assert reader.report.read_commands == 4
    assert reader.report.nonfresh_reads == 0
    assert reader.report.suspicious_ranges == ()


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
        # Learn a complete healthy area through the ordinary session first:
        # the 512 sectors before sector 1913.
        session.read(SectorAddress(1913), SectorCount(1), cancel, bypass_cache=True)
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
        # and 1290. When the one before the block fails, the same acquisition
        # uses the older complete area.
        result = reader.read(SectorAddress(900), SectorCount(8), cancel)

    assert result.pcm == AlbumPcm(workspace.album.layout).read(
        SampleFramePosition(900 * 588), SampleFrameCount(8 * 588)
    )
    assert reader.report.read_errors == 0
    assert reader.report.read_commands == 2
    assert reader.report.nonfresh_reads == 0
    assert reader.report.suspicious_ranges == ()
    plans = [
        r.__dict__
        for r in caplog.records
        if getattr(r, "read_event", None) == "cache_plan"
    ]
    assert all(plan["clearing_commands"] == 8 for plan in plans)
    # The block's first reading needs no clearing: it was never returned.
    assert [plan["start_sector"] for plan in plans] == [1401, 388, 1401]
    assert plans[-1]["known_readable_window"]
