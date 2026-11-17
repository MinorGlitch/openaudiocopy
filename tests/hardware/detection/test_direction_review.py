"""Displacement must avoid cached audio on either side of a requested range."""

from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.detection.model import (
    Choice,
    DriveOptions,
    DriveRecord,
)
from openaudiocopy.devices.hardware.detection.run import detect
from openaudiocopy.devices.hardware.detection.strategy import configure
from openaudiocopy.devices.hardware.interfaces import AudioTransfer

from .fakes import DetectionBackend, DetectionConnection


class BufferedBackend(DetectionBackend):
    """A command buffer can retain overlapping, already cached sectors."""

    def __init__(self, prefetch: int) -> None:
        super().__init__()
        self.info = replace(self.info, max_read_sectors=SectorCount(64))
        self.prefetch = prefetch

    def connect(self, identifier: str, cancel: CancellationToken) -> BufferedConnection:
        assert identifier == self.info.identifier
        cancel.check()
        connection = BufferedConnection(self)
        self.connections.append(connection)
        return connection


class BufferedConnection(DetectionConnection):
    def __init__(self, backend: BufferedBackend) -> None:
        super().__init__(backend)
        self.buffered = backend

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
        assert not bypass_cache
        backend = self.buffered
        if start + count > 4056:
            backend.elapsed += 0.01
            raise DeviceError(DeviceErrorCode.READ_FAILED, "Unreadable disc tail")

        backend.log.append((start, count))
        cached = all(
            position in backend.cache for position in range(start, start + count)
        )
        if not cached:
            # One-sector requests do not start read-ahead. Multi-sector reads
            # retain overlapping cached samples in their new command buffer.
            following = backend.prefetch if count > 1 else 0
            previous = dict(backend.cache)
            backend.cache.clear()
            for position in range(start, min(4056, start + count + following)):
                if position in previous:
                    backend.cache[position] = previous[position]
                    continue

                backend.physical_reads[position] += 1
                data = backend.raw[position * 2352 : (position + 1) * 2352]
                if (
                    position in backend.corrupt_first
                    and backend.physical_reads[position] == 1
                ):
                    data = bytes([data[0] ^ 0x80]) + data[1:]
                backend.cache[position] = data

        backend.elapsed += 0.0003 if cached else 0.012
        data = b"".join(
            backend.cache[position] for position in range(start, start + count)
        )
        if c2:
            data = b"".join(
                data[offset : offset + 2352] + bytes(294)
                for offset in range(0, len(data), 2352)
            )
        return AudioTransfer(data, c2_pointers=c2)


@pytest.mark.parametrize("prefetch", [64, 96])
@pytest.mark.parametrize("c2", [False, True])
def test_inward_probe_targets_do_not_authorize_stale_backward_displacement(
    prefetch: int, c2: bool
) -> None:
    backend = BufferedBackend(prefetch)
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    result = detect(drive, token, clock=backend.clock)
    cache = result.c2_cache if c2 else result.cache
    assert cache.rule is not None

    options = DriveOptions(c2=Choice.ON if c2 else Choice.OFF)
    configured = configure(drive, DriveRecord(result, options))
    backend.cache.clear()
    backend.physical_reads.clear()
    backend.log.clear()
    backend.corrupt_first.add(1000)
    expected = backend.raw[1000 * 2352 : 1064 * 2352]

    with configured.open(configured.layout.media_id) as session:
        original = session.read(SectorAddress(1000), SectorCount(64), token, c2=c2)
        assert original.pcm != expected
        before = backend.physical_reads[1000]
        corrected = session.read(
            SectorAddress(1000),
            SectorCount(64),
            token,
            bypass_cache=True,
            c2=c2,
        )

    assert corrected.fresh
    assert backend.physical_reads[1000] > before
    assert corrected.pcm == expected
    assert cache.rule.read_ahead_sectors >= prefetch
    assert len(backend.cache) <= 64 + prefetch
    assert all(connection.closed for connection in backend.connections)
