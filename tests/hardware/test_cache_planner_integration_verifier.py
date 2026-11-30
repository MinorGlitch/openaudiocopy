"""Ordinary sessions retain older readable clearing coverage after nearby failures."""

from dataclasses import replace

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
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


def test_both_nearby_failures_preserve_older_overlapping_coverage() -> None:
    backend = ChangingClearingBackend()
    cancel = CancellationToken()
    rule = replace(backend.cache_rule(), eviction_sectors=SectorCount(16))
    drive = (
        HardwareService(backend)
        .load(backend.info.identifier, cancel)
        .with_cache_rule(rule)
    )
    elapsed = 0.0

    def after_read() -> None:
        nonlocal elapsed
        elapsed += 1.0

    # Every command takes one second, so measured cost favours no window.
    backend.after_read = after_read

    with drive.open(drive.layout.media_id) as session:
        assert isinstance(session, HardwareSession)
        session._clock = lambda: elapsed

        # The first read of the session and the repeat of sector 60 each clear
        # the cache with the sixteen sectors that end two before the target.
        for target in (44, 60, 60):
            session.read(
                SectorAddress(target), SectorCount(1), cancel, bypass_cache=True
            )
        assert session._cache_planner.readable_ranges == (
            SectorRead(SectorAddress(26), SectorCount(32)),
        )

        backend.bad_sectors = (5, 30)
        backend.corrupt_first.add(20)
        # An ordinary read returns the wrong audio and leaves it cached.
        cached = session.read(SectorAddress(20), SectorCount(1), cancel)
        assert cached.pcm != backend.raw[20 * 2352 : 21 * 2352]

        before = len(backend.log)
        block = session.read(
            SectorAddress(20), SectorCount(1), cancel, bypass_cache=True
        )
        readable = session._cache_planner.readable_ranges

    # The window before the target holds sector 5. The older coverage supplies
    # sectors 26 to 42 after the target, which hold sector 30; without the
    # failed packet it still supplies sectors 34 to 50, and those clear the
    # cache.
    assert backend.log[before:-1] == [
        (2, 8),
        (26, 8),
        (34, 8),
        (42, 8),
    ]
    assert readable == (SectorRead(SectorAddress(34), SectorCount(24)),)
    assert block.acquisition_id == 4 and block.fresh
    assert block.pcm == backend.raw[20 * 2352 : 21 * 2352]
    assert backend.physical_reads[20] == 2
