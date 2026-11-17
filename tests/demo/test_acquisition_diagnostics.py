"""The virtual workspace exposes real validated C2 evidence in diagnostics."""

import logging
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.demo.catalog import Scenario, album_by_key
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.devices.hardware.capabilities import CacheMethod, CacheRule


@pytest.mark.parametrize("c2", [False, True])
def test_validated_audio_distinguishes_c2_absence_from_measured_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    c2: bool,
) -> None:
    monkeypatch.setenv("OPENAUDIOCOPY_VIRTUAL_FAST", "1")
    caplog.set_level(logging.DEBUG, logger="openaudiocopy.devices.hardware.acquisition")
    workspace = open_workspace(tmp_path, album_by_key("quick"), Scenario.RECOVERABLE)
    drive = workspace.drive.with_cache_rule(
        CacheRule(CacheMethod.DISPLACE, SectorCount(32))
    )
    token = CancellationToken()
    with drive.open(drive.layout.media_id) as session:
        block = session.read(
            SectorAddress(390), SectorCount(1), token, bypass_cache=True, c2=c2
        )

    records = [
        r.__dict__
        for r in caplog.records
        if getattr(r, "read_event", None) == "audio_validated"
    ]
    assert len(records) == 1
    record = records[0]
    assert record["acquisition_id"] == block.acquisition_id
    assert record["fresh"] is True
    assert record["acquisition_seconds"] >= 0
    if c2:
        assert block.c2_masks is not None
        assert (
            record["c2_marked_frames"]
            == len(block.c2_masks) - block.c2_masks.count(0)
            == 1
        )
    else:
        assert block.c2_masks is None
        assert record["c2_marked_frames"] is None
