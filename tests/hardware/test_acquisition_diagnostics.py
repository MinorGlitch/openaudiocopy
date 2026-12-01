"""Diagnostics measure complete acquisition cost without changing read behavior."""

import logging
from dataclasses import replace

import pytest
from support.cache import RegionTimedBackend
from support.scripted_drive import FakeBackend, FakeConnection

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.interfaces import AudioTransfer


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


class FlaggedConnection(FakeConnection):
    def read_audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
    ) -> AudioTransfer:
        transfer = super().read_audio(
            start, count, cancel, bypass_cache=bypass_cache, c2=c2
        )
        if c2 and self.backend.transfer_override is None:
            data = bytearray(transfer.data)
            data[2352:2354] = b"\x81\xff"
            transfer = replace(transfer, data=bytes(data))
        return transfer


class FlaggedBackend(FakeBackend):
    def connect(self, identifier: str, cancel: CancellationToken) -> FlaggedConnection:
        assert identifier == self.info.identifier
        cancel.check()
        connection = FlaggedConnection(self)
        self.connections.append(connection)
        return connection


@pytest.mark.parametrize("c2", [False, True])
def test_only_normalized_audio_gets_quality_and_cost_diagnostics(
    c2: bool, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="openaudiocopy.devices.hardware.acquisition")
    backend = FlaggedBackend()
    cancel = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, cancel)
    with drive.open(drive.layout.media_id) as session:
        block = session.read(SectorAddress(0), SectorCount(1), cancel, c2=c2)

    records = [
        r.__dict__
        for r in caplog.records
        if getattr(r, "read_event", None) == "audio_validated"
    ]
    assert len(records) == 1
    assert backend.reads == 1
    record = records[0]
    assert record["start_sector"] == block.start
    assert record["sector_count"] == 1
    assert record["fresh"] is block.fresh is True
    assert record["acquisition_id"] == block.acquisition_id == 1
    assert record["acquisition_seconds"] >= 0
    assert record["c2_marked_frames"] == (4 if c2 else None)
    assert block.pcm == backend.raw[block.start * 2352 : (block.start + 1) * 2352]


def test_invalid_payload_is_not_logged_as_validated_audio(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG, logger="openaudiocopy.devices.hardware.acquisition")
    backend = FlaggedBackend()
    backend.transfer_override = AudioTransfer(b"short", c2_pointers=True, fresh=True)
    cancel = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, cancel)
    with drive.open(drive.layout.media_id) as session, pytest.raises(DeviceError):
        session.read(SectorAddress(0), SectorCount(1), cancel, c2=True)

    assert not any(
        getattr(r, "read_event", None) == "audio_validated" for r in caplog.records
    )
