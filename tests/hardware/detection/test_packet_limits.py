"""Feature detection must qualify the packet geometry used for secure reads."""

from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.extraction.secure.reader import SecureReader
from openaudiocopy.core.models.recovery import RecoveryQuality, SecureSettings
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.detection.cache import (
    detect_cache,
    validate_cache_rule,
)
from openaudiocopy.devices.hardware.detection.io import Samples
from openaudiocopy.devices.hardware.detection.model import DriveRecord, Outcome
from openaudiocopy.devices.hardware.detection.run import detect
from openaudiocopy.devices.hardware.detection.strategy import select_strategy
from openaudiocopy.devices.hardware.interfaces import AudioTransfer

from ..test_cache_packets import PacketLimitedBackend
from .fakes import DetectionBackend, DetectionConnection
from .test_speeds import RateBackend, RateConnection


@pytest.mark.parametrize("pcm_limit,c2_limit", [(3, 3), (4, 3), (6, 4), (8, 6)])
def test_qualified_packet_limits_reach_the_secure_reader(
    monkeypatch: pytest.MonkeyPatch, pcm_limit: int, c2_limit: int
) -> None:
    backend = DetectionBackend()
    backend.info = replace(backend.info, max_read_sectors=SectorCount(64))
    native_read = DetectionConnection.read_audio

    def read(
        self: DetectionConnection,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
    ) -> AudioTransfer:
        if count > (c2_limit if c2 else pcm_limit):
            raise DeviceError(
                DeviceErrorCode.READ_FAILED, "Cannot transfer this packet"
            )
        return native_read(self, start, count, cancel, bypass_cache=bypass_cache, c2=c2)

    monkeypatch.setattr(DetectionConnection, "read_audio", read)
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    with drive.inspect(token, clock=backend.clock) as session:
        samples = Samples(
            session, token, drive.info.max_read_sectors, clock=backend.clock
        )
        pcm = detect_cache(samples)
        c2 = detect_cache(samples, c2=True)
        assert pcm.rule is not None and c2.rule is not None
        assert pcm.rule.max_read_sectors == pcm_limit
        assert c2.rule.max_read_sectors == c2_limit
        assert validate_cache_rule(samples, c2.rule, c2=True)
        if pcm_limit > c2_limit:
            assert validate_cache_rule(samples, pcm.rule, c2=True) is None

    # Start a separate insertion with cold cache and no audio from the probes.
    extraction = PacketLimitedBackend(pcm_limit)
    extraction.corrupt_first.update(range(20, 28))
    new_drive = HardwareService(extraction).load(extraction.info.identifier, token)
    # Each insertion uses its own eviction calibration. Only copy the packet size.
    rule = replace(
        extraction.cache_rule(),
        eviction_sectors=SectorCount(16),
        max_read_sectors=pcm.rule.max_read_sectors,
    )
    new_drive = new_drive.with_cache_rule(rule)
    with new_drive.open(new_drive.layout.media_id) as session:
        reader = SecureReader(
            session,
            new_drive.info,
            SampleRange(SampleFramePosition(0), SampleFramePosition(72 * 588)),
            SecureSettings(
                align_reads=False, bypass_cache=True, quality=RecoveryQuality.LOW
            ),
        )
        audio = reader.read(SectorAddress(20), SectorCount(8), token)
    assert audio.pcm == extraction.raw[20 * 2352 : 28 * 2352]
    assert reader.report.nonfresh_reads == 0
    assert all(extraction.physical_reads[i] >= 3 for i in range(20, 28))


@pytest.mark.parametrize("maximum", [1, 3])
def test_short_c2_commands_still_detect_unflagged_errors(
    monkeypatch: pytest.MonkeyPatch, maximum: int
) -> None:
    backend = DetectionBackend()
    backend.info = replace(backend.info, max_read_sectors=SectorCount(64))
    native_read = DetectionConnection.read_audio

    def read(
        self: DetectionConnection,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
    ) -> AudioTransfer:
        if count > maximum:
            raise DeviceError(DeviceErrorCode.UNSUPPORTED, "Illegal transfer length")
        packet = native_read(
            self, start, count, cancel, bypass_cache=bypass_cache, c2=c2
        )
        if not c2:
            return packet
        data = bytearray(packet.data)
        data[400] ^= 0xFF
        return replace(packet, data=bytes(data))

    monkeypatch.setattr(DetectionConnection, "read_audio", read)
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    result = detect(drive, token, clock=backend.clock)
    assert result.c2_cache.rule is not None
    assert result.c2_cache.rule.max_read_sectors == maximum
    assert result.accurate_stream.outcome == Outcome.INCONCLUSIVE
    assert result.c2_reliable.outcome == Outcome.NO
    assert not select_strategy(DriveRecord(result)).secure.use_c2


def test_smaller_packets_at_lower_rates_keep_the_measured_eviction_size(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = RateBackend()

    def constant_cache() -> None:
        backend.capacity = 3
        backend.read_ahead = 0

    backend.after_speed = constant_cache
    native_read = RateConnection.read_audio

    def read(
        self: RateConnection,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
    ) -> AudioTransfer:
        if count > {4224: 64, 1408: 32, 704: 16}[backend.rate]:
            raise DeviceError(
                DeviceErrorCode.READ_FAILED, "Cannot transfer this packet"
            )
        return native_read(self, start, count, cancel, bypass_cache=bypass_cache, c2=c2)

    monkeypatch.setattr(RateConnection, "read_audio", read)
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    result = detect(drive, token, clock=backend.clock)
    for cache in (result.cache, result.c2_cache):
        assert cache.rule is not None
        assert cache.rule.max_read_sectors == 16
        assert cache.rule.eviction_sectors == 32
        assert cache.rule.tested_speeds is not None
        assert set(cache.rule.tested_speeds) == {None, 704, 1408, 4224}
