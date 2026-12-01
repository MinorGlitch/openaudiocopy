"""Slow successful reads feed the same cache planner in the virtual workspace."""

import logging
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.units import (
    SampleFrameCount,
    SampleFramePosition,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.demo.audio import AlbumPcm
from openaudiocopy.demo.catalog import Scenario, album_by_key
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.devices.hardware.capabilities import CacheMethod, CacheRule


class ElapsedWaitToken(CancellationToken):
    """Add every wait to an elapsed time that serves as the reader's clock."""

    def __init__(self) -> None:
        super().__init__()
        self.seconds = 0.0

    def wait(self, seconds: float) -> None:
        self.check()
        self.seconds += seconds

    def clock(self) -> float:
        return self.seconds


@pytest.mark.real_timing
def test_virtual_slow_region_relocates_full_clearing_and_keeps_exact_pcm(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="openaudiocopy.devices.hardware.acquisition")
    workspace = open_workspace(tmp_path, album_by_key("quick"), Scenario.SLOW_REGION)
    rule = CacheRule(CacheMethod.DISPLACE, SectorCount(32))
    drive = workspace.drive.with_cache_rule(rule)
    token = ElapsedWaitToken()
    elapsed = []
    # The normal session with a deterministic clock observes the virtual transport's
    # ordinary waits. No planner feedback or audio success is injected by the test.
    with drive._open(
        drive.layout.media_id, token, drive.info, rule, token.clock
    ) as session:
        # The slow region is sectors 390-453, so the window that ends at sector
        # 456 lies in it. Only a repeat of returned audio is cleared: the second
        # read returns the target, the third measures the slow window before it
        # and the fourth moves to the fast window the first read measured.
        for start in (1000, 456, 456, 456):
            before = token.clock()
            block = session.read(
                SectorAddress(start), SectorCount(8), token, bypass_cache=True
            )
            elapsed.append(token.clock() - before)
            assert block.fresh
            assert block.pcm == AlbumPcm(workspace.album.layout).read(
                SampleFramePosition(start * 588), SampleFrameCount(8 * 588)
            )
        session.set_read_speed(None, token)
        assert (
            session._cache_planner.estimated_seconds(
                session._cache_planner.readable_ranges[0]
            )
            is None
        )

    plans = [
        r.__dict__
        for r in caplog.records
        if getattr(r, "read_event", None) == "cache_plan"
    ]
    assert [r["start_sector"] for r in plans] == [968, 424, 968]
    assert all(r["sector_count"] == 32 and r["clearing_commands"] == 1 for r in plans)
    assert plans[-1]["estimated_clearing_seconds"] is not None
    assert elapsed[-1] < elapsed[-2] / 2
    assert not any(getattr(r, "read_event", None) == "failed" for r in caplog.records)
