"""Diagnostics measure complete acquisition cost without changing read behavior."""

import logging
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, ReadBlock, ReadRequest
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware import HardwareService

from .test_cache_timing_integration_verifier import RegionTimedBackend


@pytest.mark.parametrize("grouped", [False, True])
def test_acquisition_records_include_clearing_time_once_per_sweep(
    grouped: bool, caplog: pytest.LogCaptureFixture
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
    blocks: list[ReadBlock] = []
    with drive._open(
        drive.layout.media_id, token, drive.info, rule, backend.clock
    ) as session:
        before = backend.seconds
        if grouped:
            session.read_group(
                (
                    ReadRequest(SectorAddress(10), SectorCount(1)),
                    ReadRequest(SectorAddress(11), SectorCount(1)),
                ),
                token,
                before_read=lambda _: None,
                received=lambda _, block: blocks.append(block),
                bypass_cache=True,
            )
        else:
            blocks.append(
                session.read(
                    SectorAddress(10), SectorCount(1), token, bypass_cache=True
                )
            )
        elapsed = backend.seconds - before

    records = [
        r.__dict__
        for r in caplog.records
        if getattr(r, "read_event", None) == "audio_validated"
    ]
    assert len(records) == len(blocks)
    assert sum(r["acquisition_seconds"] for r in records) == pytest.approx(elapsed)
    assert records[0]["acquisition_seconds"] > 1.0
    for record, block in zip(records, blocks, strict=True):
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
