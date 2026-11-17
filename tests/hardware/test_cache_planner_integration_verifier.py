"""Ordinary sessions retain older readable clearing coverage after nearby failures."""

from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import (
    CachePreparationError,
    DeviceError,
    DeviceErrorCode,
    ReadBlock,
    ReadRequest,
)
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.cache import SectorRead
from openaudiocopy.devices.hardware.interfaces import AudioTransfer
from openaudiocopy.devices.hardware.session import HardwareSession

from .cache_fakes import CachedBackend, CachedConnection


class ChangingClearingConnection(CachedConnection):
    def read_audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
    ) -> AudioTransfer:
        cancel.check()
        assert isinstance(self.source, ChangingClearingBackend)
        if any(start <= bad < start + count for bad in self.source.bad_sectors):
            self.source.log.append((start, count))
            raise DeviceError(
                DeviceErrorCode.READ_FAILED, "Clearing area became unreadable"
            )
        return super().read_audio(
            start, count, cancel, bypass_cache=bypass_cache, c2=c2
        )


class ChangingClearingBackend(CachedBackend):
    def __init__(self) -> None:
        super().__init__(capacity=8, read_ahead=2)
        self.bad_sectors: tuple[int, ...] = ()

    def connect(
        self, identifier: str, cancel: CancellationToken
    ) -> ChangingClearingConnection:
        assert identifier == self.info.identifier
        cancel.check()
        connection = ChangingClearingConnection(self)
        self.connections.append(connection)
        return connection


@pytest.mark.parametrize("grouped", [False, True])
def test_both_nearby_failures_preserve_older_overlapping_coverage(
    grouped: bool,
) -> None:
    backend = ChangingClearingBackend()
    cancel = CancellationToken()
    rule = replace(backend.cache_rule(), eviction_sectors=SectorCount(16))
    drive = (
        HardwareService(backend)
        .load(backend.info.identifier, cancel)
        .with_cache_rule(rule)
    )
    with drive.open(drive.layout.media_id) as session:
        assert isinstance(session, HardwareSession)
        for target in (7, 11, 15, 19, 23):
            session.read(
                SectorAddress(target), SectorCount(1), cancel, bypass_cache=True
            )
        assert session._cache_planner.readable_ranges == (
            SectorRead(SectorAddress(10), SectorCount(32)),
        )
        backend.bad_sectors = (38, 53)
        targets = (48, 49) if grouped else (48,)
        for target in targets:
            backend.corrupt_first.add(target)
            assert (
                backend.sector(target)
                != backend.raw[target * 2352 : (target + 1) * 2352]
            )
        received: list[ReadBlock] = []

        def read() -> None:
            if grouped:
                session.read_group(
                    tuple(
                        ReadRequest(SectorAddress(target), SectorCount(1))
                        for target in targets
                    ),
                    cancel,
                    before_read=lambda _: None,
                    received=lambda _, block: received.append(block),
                    bypass_cache=True,
                )
            else:
                received.append(
                    session.read(
                        SectorAddress(48), SectorCount(1), cancel, bypass_cache=True
                    )
                )

        before = len(backend.log)
        with pytest.raises(CachePreparationError):
            read()
        assert not received
        with pytest.raises(CachePreparationError):
            read()
        assert not received
        assert session._cache_planner.readable_ranges == (
            SectorRead(SectorAddress(10), SectorCount(24)),
        )
        before_success = len(backend.log)
        read()

    assert backend.log[before_success : before_success + 2] == [(18, 8), (26, 8)]
    assert len(backend.log) - before == 5 + len(targets)
    assert all(block.acquisition_id == 6 and block.fresh for block in received)
    for target, block in zip(targets, received, strict=True):
        assert block.pcm == backend.raw[target * 2352 : (target + 1) * 2352]
        assert backend.physical_reads[target] == 2
