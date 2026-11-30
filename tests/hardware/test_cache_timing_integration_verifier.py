"""Measured cache choices adapt through ordinary sessions."""

from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.cache import SectorRead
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


def test_measured_cost_changes_location_and_relearns_when_regions_change() -> None:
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
        # The session's first clearing window, 40-55, measures fast audio.
        session.read(SectorAddress(56), SectorCount(1), cancel, bypass_cache=True)
        assert backend.log == [(40, 8), (48, 8), (56, 1)]

        # An individual read is cleared only when it repeats returned audio,
        # so the target is first returned by a read that may come from the cache.
        session.read(SectorAddress(10), SectorCount(1), cancel)

        for attempt in range(4):
            if attempt == 2:
                backend.costs[11:28] = [0.001] * 17
                backend.costs[40:56] = [0.2] * 16
            before = backend.seconds
            command = len(backend.log)
            block = session.read(
                SectorAddress(10), SectorCount(1), cancel, bypass_cache=True
            )
            elapsed.append(backend.seconds - before)
            windows.append(backend.log[command : command + 2])
            assert len(backend.log) - command == 3
            assert block.fresh and block.acquisition_id == attempt + 2
            assert block.pcm == backend.raw[10 * 2352 : 11 * 2352]

    # No window fits before sector 10, so the nearest one follows the target.
    assert windows == [
        [(11, 8), (19, 8)],
        [(40, 8), (48, 8)],
        [(40, 8), (48, 8)],
        [(11, 8), (19, 8)],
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
    after_failure: list[tuple[object, ...]] = []

    with drive._open(
        drive.layout.media_id, cancel, drive.info, rule, backend.clock
    ) as session:
        assert isinstance(session, HardwareSession)
        planner = session._cache_planner

        def record_after_failure() -> None:
            # The first command after the failed one starts the next window.
            if len(backend.log) == 3:
                after_failure.append(
                    (
                        planner.readable_ranges,
                        planner._costs,
                        planner._entry_seconds,
                        backend.physical_reads[10],
                    )
                )

        backend.after_read = record_after_failure
        block = session.read(
            SectorAddress(10), SectorCount(1), cancel, bypass_cache=True
        )

        # Only the sixteen sectors after the target can clear this cache. The
        # read of its first half published nothing when the second half failed.
        assert backend.log[:2] == [(11, 8), (19, 8)]
        assert after_failure == [((), (), None, 0)]

        # The same acquisition read the window again in four-sector packets of
        # 0.4 s each. The failed packet's sectors keep their size restriction.
        assert backend.log[2:] == [(11, 4), (15, 4), (19, 4), (23, 4), (10, 1)]
        window = SectorRead(SectorAddress(11), SectorCount(16))
        assert planner.estimated_seconds(window) == pytest.approx(1.6)
        assert planner._entry_seconds == pytest.approx(0.4)
        assert planner.readable_ranges == (
            SectorRead(SectorAddress(11), SectorCount(8)),
        )

    assert block.fresh and block.acquisition_id == 1
    assert block.pcm == backend.raw[10 * 2352 : 11 * 2352]
    assert backend.physical_reads[10] == 1
