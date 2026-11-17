"""Diagnostics describe validated reads without adding acceptance or side effects."""

import logging
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import (
    DeviceError,
    GroupReadSession,
    ReadBlock,
    ReadRequest,
)
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.interfaces import AudioTransfer

from .fakes import FakeBackend, FakeConnection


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


@pytest.mark.parametrize("grouped", [False, True])
@pytest.mark.parametrize("c2", [False, True])
def test_only_normalized_audio_gets_quality_and_cost_diagnostics(
    grouped: bool, c2: bool, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="openaudiocopy.devices.hardware.acquisition")
    backend = FlaggedBackend()
    cancel = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, cancel)
    received: list[ReadBlock] = []
    with drive.open(drive.layout.media_id) as session:
        if grouped:
            assert isinstance(session, GroupReadSession)
            session.read_group(
                (
                    ReadRequest(SectorAddress(0), SectorCount(1)),
                    ReadRequest(SectorAddress(1), SectorCount(1)),
                ),
                cancel,
                before_read=lambda _: None,
                received=lambda _, block: received.append(block),
                c2=c2,
            )
        else:
            received.append(
                session.read(SectorAddress(0), SectorCount(1), cancel, c2=c2)
            )
    records = [
        r.__dict__
        for r in caplog.records
        if getattr(r, "read_event", None) == "audio_validated"
    ]
    assert len(records) == len(received) == (2 if grouped else 1)
    assert backend.reads == len(received)
    for record, block in zip(records, received, strict=True):
        assert record["start_sector"] == block.start
        assert record["sector_count"] == 1
        assert record["fresh"] is block.fresh is True
        assert record["acquisition_id"] == block.acquisition_id == 1
        assert record["acquisition_seconds"] >= 0
        assert record["c2_marked_frames"] == (4 if c2 else None)
        assert block.pcm == backend.raw[block.start * 2352 : (block.start + 1) * 2352]


@pytest.mark.parametrize("grouped", [False, True])
def test_invalid_payload_is_not_logged_as_validated_audio(
    grouped: bool, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="openaudiocopy.devices.hardware.acquisition")
    backend = FlaggedBackend()
    backend.transfer_override = AudioTransfer(b"short", c2_pointers=True, fresh=True)
    cancel = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, cancel)
    received: list[ReadBlock] = []
    with drive.open(drive.layout.media_id) as session, pytest.raises(DeviceError):
        if grouped:
            assert isinstance(session, GroupReadSession)
            session.read_group(
                (ReadRequest(SectorAddress(0), SectorCount(1)),),
                cancel,
                before_read=lambda _: None,
                received=lambda _, block: received.append(block),
                c2=True,
            )
        else:
            received.append(
                session.read(SectorAddress(0), SectorCount(1), cancel, c2=True)
            )
    assert not received
    assert not any(
        getattr(r, "read_event", None) == "audio_validated" for r in caplog.records
    )
