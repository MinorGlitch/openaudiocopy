"""Feature detection must qualify the packet geometry used for secure reads."""

from dataclasses import replace

import pytest
from support.cache import PacketLimitedBackend
from support.scripted_drive import DetectionBackend, DetectionConnection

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
from openaudiocopy.devices.hardware.detection.cache import detect_cache
from openaudiocopy.devices.hardware.detection.io import Samples
from openaudiocopy.devices.hardware.detection.model import Outcome
from openaudiocopy.devices.hardware.detection.run import detect
from openaudiocopy.devices.hardware.interfaces import AudioTransfer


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
        # One rule serves both formats, so its commands must fit C2 reads too.
        both = detect_cache(samples, c2_packets=True)
        assert pcm.rule is not None and both.rule is not None
        assert pcm.rule.max_read_sectors == pcm_limit
        assert both.rule.max_read_sectors == c2_limit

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
def test_a_transport_with_short_commands_is_still_detected(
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
        return native_read(self, start, count, cancel, bypass_cache=bypass_cache, c2=c2)

    monkeypatch.setattr(DetectionConnection, "read_audio", read)
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)

    result = detect(drive, token, clock=backend.clock)

    assert result.c2_support.outcome == Outcome.YES
    assert result.cache.rule is not None
    assert result.cache.rule.max_read_sectors == maximum
    # The alignment comparison needs five sectors in one command.
    assert result.accurate_stream.outcome == Outcome.INCONCLUSIVE
