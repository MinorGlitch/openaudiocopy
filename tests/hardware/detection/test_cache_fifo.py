"""A displacement rule must work when some of its window is already cached."""

import pytest
from support.scripted_drive import DetectionBackend

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.cache import CachePlanner, SectorRead
from openaudiocopy.devices.hardware.detection.model import DriveRecord
from openaudiocopy.devices.hardware.detection.run import detect
from openaudiocopy.devices.hardware.detection.strategy import configure


class FifoDetectionBackend(DetectionBackend):
    """Cache hits do not change the sector's insertion order."""

    def sector(self, position: int) -> bytes:
        if position in self.cache:
            return self.cache[position]
        return super().sector(position)


@pytest.mark.parametrize("preloaded_sectors", [1, 8, 15])
@pytest.mark.parametrize("target_sector", [0, 1000, 4095])
def test_detected_displacement_evicts_target_from_prepopulated_fifo(
    preloaded_sectors: int,
    target_sector: int,
) -> None:
    backend = FifoDetectionBackend(capacity=16)
    cancel = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, cancel)
    result = detect(drive, cancel, clock=backend.clock)
    assert result.cache.rule is not None
    configured = configure(drive, DriveRecord(result))

    target = SectorAddress(target_sector)
    windows = (
        CachePlanner()
        .plan(
            drive.layout,
            SectorRead(start=target, count=SectorCount(1)),
            result.cache.rule,
            drive.info.max_read_sectors,
        )
        .reads
    )
    backend.cache.clear()
    backend.physical_reads.clear()
    backend.corrupt_first.add(target)
    expected = backend.raw[target * 2352 : (target + 1) * 2352]

    with configured.open(configured.layout.media_id) as session:
        # These hits will not advance FIFO order during displacement. The
        # subsequently acquired target is younger than all preloaded sectors.
        for position in range(windows[0].start, windows[0].start + preloaded_sectors):
            session.read(SectorAddress(position), SectorCount(1), cancel)
        initial = session.read(target, SectorCount(1), cancel)
        assert initial.pcm != expected
        before = backend.physical_reads[target]

        repeated = session.read(target, SectorCount(1), cancel, bypass_cache=True)
        assert backend.physical_reads[target] > before
        assert repeated.fresh
        assert repeated.pcm == expected

    assert all(connection.closed for connection in backend.connections)
