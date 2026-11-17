"""Measured cache choices adapt through ordinary individual and grouped sessions."""

from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import CachePreparationError, ReadBlock, ReadRequest
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.interfaces import AudioTransfer
from openaudiocopy.devices.hardware.session import HardwareSession

from .cache_fakes import CachedBackend, CachedConnection


class RegionTimedConnection(CachedConnection):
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
        assert isinstance(self.source, RegionTimedBackend)
        self.source.seconds += sum(
            self.source.costs[sector] for sector in range(start, start + count)
        )
        return transfer


class RegionTimedBackend(CachedBackend):
    def __init__(self) -> None:
        super().__init__(capacity=8)
        self.seconds = 0.0
        self.costs = [0.001] * 72
        self.costs[11:28] = [0.1] * 17

    def clock(self) -> float:
        return self.seconds

    def connect(
        self, identifier: str, cancel: CancellationToken
    ) -> RegionTimedConnection:
        cancel.check()
        assert identifier == self.info.identifier
        connection = RegionTimedConnection(self)
        self.connections.append(connection)
        return connection


@pytest.mark.parametrize("grouped", [False, True])
def test_measured_cost_changes_location_and_relearns_when_regions_change(
    grouped: bool,
) -> None:
    backend = RegionTimedBackend()
    cancel = CancellationToken()
    rule = replace(backend.cache_rule(), eviction_sectors=SectorCount(16))
    drive = (
        HardwareService(backend)
        .load(backend.info.identifier, cancel)
        .with_cache_rule(rule)
    )
    elapsed = []
    windows = []
    with drive._open(
        drive.layout.media_id, cancel, drive.info, rule, backend.clock
    ) as session:
        assert isinstance(session, HardwareSession)
        session.read(SectorAddress(39), SectorCount(1), cancel, bypass_cache=True)
        targets = (10, 11) if grouped else (10,)

        for attempt in range(4):
            if attempt == 2:
                backend.costs[11:28] = [0.001] * 17
                backend.costs[40:56] = [0.2] * 16
            before = backend.seconds
            command = len(backend.log)
            received: list[ReadBlock] = []
            if grouped:
                session.read_group(
                    tuple(
                        ReadRequest(SectorAddress(target), SectorCount(1))
                        for target in targets
                    ),
                    cancel,
                    before_read=lambda _: None,
                    received=lambda _, block, received=received: received.append(block),
                    bypass_cache=True,
                )
            else:
                received.append(
                    session.read(
                        SectorAddress(10), SectorCount(1), cancel, bypass_cache=True
                    )
                )
            elapsed.append(backend.seconds - before)
            windows.append(backend.log[command : command + 2])
            assert len(backend.log) - command == 2 + len(targets)
            assert all(
                block.fresh and block.acquisition_id == attempt + 2
                for block in received
            )
            for target, block in zip(targets, received, strict=True):
                assert block.pcm == backend.raw[target * 2352 : (target + 1) * 2352]

    nearby = 12 if grouped else 11
    assert windows == [
        [(nearby, 8), (nearby + 8, 8)],
        [(40, 8), (48, 8)],
        [(40, 8), (48, 8)],
        [(nearby, 8), (nearby + 8, 8)],
    ]
    assert elapsed[1] < elapsed[0] / 4
    assert elapsed[3] < elapsed[2] / 4


def test_partial_clearing_does_not_publish_costs_or_freshness() -> None:
    backend = RegionTimedBackend()
    cancel = CancellationToken()
    rule = replace(backend.cache_rule(), eviction_sectors=SectorCount(16))
    drive = (
        HardwareService(backend)
        .load(backend.info.identifier, cancel)
        .with_cache_rule(rule)
    )
    backend.fail_at = 2
    with drive._open(
        drive.layout.media_id, cancel, drive.info, rule, backend.clock
    ) as session:
        assert isinstance(session, HardwareSession)
        with pytest.raises(CachePreparationError):
            session.read(SectorAddress(10), SectorCount(1), cancel, bypass_cache=True)
        assert not session._cache_planner.readable_ranges
        assert session._cache_planner._costs == ()
        assert session._cache_planner._entry_seconds is None
    assert backend.physical_reads[10] == 0
