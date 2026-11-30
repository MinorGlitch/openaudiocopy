"""Diagnostics measure complete acquisition cost without changing read behavior."""

import logging
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware import HardwareService

from .test_cache_timing_integration_verifier import RegionTimedBackend


def test_acquisition_record_includes_clearing_time(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG, logger="openaudiocopy.devices.hardware.acquisition")
    backend = RegionTimedBackend()
    token = CancellationToken()
    rule = replace(backend.cache_rule(), eviction_sectors=SectorCount(16))
    drive = (
        HardwareService(backend)
        .load(backend.info.identifier, token)
        .with_cache_rule(rule)
    )
    with drive._open(
        drive.layout.media_id, token, drive.info, rule, backend.clock
    ) as session:
        before = backend.seconds
        block = session.read(
            SectorAddress(10), SectorCount(1), token, bypass_cache=True
        )
        elapsed = backend.seconds - before

    records = [
        r.__dict__
        for r in caplog.records
        if getattr(r, "read_event", None) == "audio_validated"
    ]
    assert len(records) == 1
    record = records[0]
    assert record["acquisition_seconds"] == pytest.approx(elapsed)
    assert record["acquisition_seconds"] > 1.0
    assert record["fresh"] == block.fresh
    assert record["acquisition_id"] == block.acquisition_id
    assert record["c2_marked_frames"] is None
    assert record["start_sector"] == block.start


def test_invalid_audio_is_not_logged_as_validated(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG, logger="openaudiocopy.devices.hardware.acquisition")
    backend = RegionTimedBackend()
    backend.short_at = 3
    token = CancellationToken()
    rule = replace(backend.cache_rule(), eviction_sectors=SectorCount(16))
    drive = (
        HardwareService(backend)
        .load(backend.info.identifier, token)
        .with_cache_rule(rule)
    )
    with (
        drive._open(
            drive.layout.media_id, token, drive.info, rule, backend.clock
        ) as session,
        pytest.raises(DeviceError),
    ):
        session.read(SectorAddress(10), SectorCount(1), token, bypass_cache=True)
    assert not any(
        getattr(r, "read_event", None) == "audio_validated" for r in caplog.records
    )
