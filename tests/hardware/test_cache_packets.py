"""Cache clearing uses its own transfer limit and always completes the window."""

from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import (
    DeviceError,
    DeviceErrorCode,
    ReadBlock,
    ReadRequest,
)
from openaudiocopy.core.extraction.secure.reader import SecureReader
from openaudiocopy.core.models.recovery import RecoveryQuality, SecureSettings
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.cache import CachePlanner, SectorRead
from openaudiocopy.devices.hardware.detection.model import (
    Choice,
    DriveOptions,
    DriveRecord,
)
from openaudiocopy.devices.hardware.detection.run import detect
from openaudiocopy.devices.hardware.detection.strategy import configure
from openaudiocopy.devices.hardware.interfaces import AudioTransfer
from openaudiocopy.devices.hardware.session import HardwareSession

from .cache_fakes import CachedBackend, CachedConnection, cache_planner
from .detection.test_direction_review import BufferedBackend


class PacketLimitedBackend(CachedBackend):
    def __init__(self, maximum: int) -> None:
        super().__init__(capacity=8, read_ahead=2)
        self.info = replace(self.info, max_read_sectors=SectorCount(64))
        self.maximum = maximum

    def sector(self, position: int) -> bytes:
        # FIFO hits leave insertion order unchanged.
        if position in self.cache:
            return self.cache[position]
        return super().sector(position)

    def connect(self, identifier: str, cancel: CancellationToken) -> PacketConnection:
        assert identifier == self.info.identifier
        cancel.check()
        connection = PacketConnection(self)
        self.connections.append(connection)
        return connection


class PacketConnection(CachedConnection):
    def __init__(self, backend: PacketLimitedBackend) -> None:
        super().__init__(backend)
        self.limited = backend

    def read_audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
    ) -> AudioTransfer:
        if count > self.limited.maximum:
            self.limited.log.append((start, count))
            raise DeviceError(DeviceErrorCode.READ_FAILED, "Native packet is too large")
        return super().read_audio(
            start, count, cancel, bypass_cache=bypass_cache, c2=c2
        )


# Known reader defect: a command the drive rejects for its size is charged to the
# region's recovery allowance like media damage. With a transfer limit below the
# advertised one, Low quality spends its 16 attempts finding the limit and then
# refuses readable audio. Detection now measures the limit; this path bypasses it.
@pytest.mark.xfail(
    strict=True,
    reason="Rejected packet sizes consume the Low recovery allowance",
)
@pytest.mark.parametrize("packet", [3, 4, 6, 8])
def test_secure_subdivision_retries_failed_cache_ranges_with_smaller_packets(
    packet: int,
) -> None:
    backend = PacketLimitedBackend(packet)
    backend.corrupt_first.update(range(20, 28))
    cancel = CancellationToken()
    rule = replace(backend.cache_rule(), eviction_sectors=SectorCount(16))
    drive = (
        HardwareService(backend)
        .load(backend.info.identifier, cancel)
        .with_cache_rule(rule)
    )

    with drive.open(drive.layout.media_id) as session:
        reader = SecureReader(
            session,
            drive.info,
            SampleRange(SampleFramePosition(0), SampleFramePosition(72 * 588)),
            SecureSettings(
                align_reads=False,
                bypass_cache=True,
                quality=RecoveryQuality.LOW,
            ),
        )
        result = reader.read(SectorAddress(20), SectorCount(8), cancel)

    assert result.pcm == backend.raw[20 * 2352 : 28 * 2352]
    assert reader.report.nonfresh_reads == 0
    assert all(backend.physical_reads[position] >= 3 for position in range(20, 28))
    assert any(count > packet for _, count in backend.log)


@pytest.mark.parametrize("rule_limit", [3, 8])
@pytest.mark.parametrize("failed_count", [1, 3, 4])
def test_other_complete_windows_are_preferred_to_failed_cache_ranges(
    rule_limit: int,
    failed_count: int,
) -> None:
    backend = PacketLimitedBackend(8)
    cancel = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, cancel)
    rule = replace(
        backend.cache_rule(),
        eviction_sectors=SectorCount(16),
        max_read_sectors=SectorCount(rule_limit),
    )
    failed = SectorRead(SectorAddress(30), SectorCount(failed_count))
    target = SectorRead(SectorAddress(20), SectorCount(8))
    reads = (
        cache_planner(failed=(failed,))
        .plan(drive.layout, target, rule, SectorCount(4))
        .reads
    )

    overlaps = any(
        read.start < failed.end and failed.start < read.end for read in reads
    )
    assert not overlaps
    assert sum(read.count for read in reads) == rule.eviction_sectors
    assert max(read.count for read in reads) <= min(rule_limit, 4)


@pytest.mark.parametrize("packet", [1, 2, 4, 8])
@pytest.mark.parametrize("resident", [1, 8, 15])
def test_small_target_packets_clear_the_entire_resident_fifo(
    packet: int, resident: int
) -> None:
    backend = PacketLimitedBackend(packet)
    cancel = CancellationToken()
    rule = replace(
        backend.cache_rule(),
        eviction_sectors=SectorCount(16),
        max_read_sectors=SectorCount(packet),
    )
    drive = (
        HardwareService(backend)
        .load(backend.info.identifier, cancel)
        .with_cache_rule(rule)
    )
    target = SectorRead(SectorAddress(20), SectorCount(packet))
    window = CachePlanner().plan(drive.layout, target, rule, SectorCount(packet)).reads
    for position in range(window[0].start, window[0].start + resident):
        backend.sector(position)
    backend.corrupt_first.add(20)
    expected = backend.raw[20 * 2352 : (20 + packet) * 2352]
    assert backend.sector(20) != expected[:2352]
    before = backend.physical_reads[20]

    with drive.open(drive.layout.media_id) as session:
        block = session.read(target.start, target.count, cancel, bypass_cache=True)

    assert block.fresh and block.acquisition_id == 1
    assert block.pcm == expected
    assert backend.physical_reads[20] > before
    assert backend.log[:-1] == [(item.start, item.count) for item in window]
    assert sum(count for _, count in backend.log[:-1]) == 16
    assert all(count <= packet for _, count in backend.log)
    assert backend.log[-1] == (20, packet)


@pytest.mark.parametrize("packet", [1, 4])
@pytest.mark.parametrize("target", [1000, 3950])
@pytest.mark.parametrize("c2", [False, True])
def test_smaller_cache_packets_preserve_directional_read_ahead_bounds(
    packet: int, target: int, c2: bool
) -> None:
    backend = BufferedBackend(prefetch=64)
    cancel = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, cancel)
    result = detect(drive, cancel, clock=backend.clock)
    cache = result.c2_cache if c2 else result.cache
    assert cache.rule is not None
    assert cache.rule.read_ahead_sectors >= 64
    options = DriveOptions(c2=Choice.ON if c2 else Choice.OFF)
    configured = configure(drive, DriveRecord(result, options))
    backend.cache.clear()
    backend.physical_reads.clear()
    backend.log.clear()
    backend.corrupt_first.add(target)
    expected = backend.raw[target * 2352 : (target + packet) * 2352]

    with configured.open(configured.layout.media_id) as session:
        original = session.read(
            SectorAddress(target), SectorCount(packet), cancel, c2=c2
        )
        assert original.pcm != expected
        before = backend.physical_reads[target]
        backend.log.clear()
        corrected = session.read(
            SectorAddress(target), SectorCount(packet), cancel, bypass_cache=True, c2=c2
        )

    assert corrected.fresh and corrected.pcm == expected
    assert backend.physical_reads[target] > before
    assert all(count <= cache.rule.max_read_sectors for _, count in backend.log)
    assert sum(count for _, count in backend.log[:-1]) == cache.rule.eviction_sectors
    if target == 3950:
        assert all(start < target for start, _ in backend.log[:-1])
    else:
        assert all(start > target for start, _ in backend.log[:-1])


REQUESTS = (
    ReadRequest(SectorAddress(20), SectorCount(2)),
    ReadRequest(SectorAddress(22), SectorCount(4)),
    ReadRequest(SectorAddress(26), SectorCount(3)),
)


def test_group_cache_packets_use_detected_limit_independently_of_audio_size() -> None:
    backend = PacketLimitedBackend(64)
    cancel = CancellationToken()
    rule = replace(backend.cache_rule(), eviction_sectors=SectorCount(16))
    drive = (
        HardwareService(backend)
        .load(backend.info.identifier, cancel)
        .with_cache_rule(rule)
    )
    delivered: list[ReadBlock] = []

    with drive.open(drive.layout.media_id) as session:
        assert isinstance(session, HardwareSession)
        session.read_group(
            REQUESTS,
            cancel,
            bypass_cache=True,
            before_read=lambda _: None,
            received=lambda _, block: delivered.append(block),
        )

    window = (
        CachePlanner()
        .plan(
            drive.layout,
            SectorRead(SectorAddress(20), SectorCount(9)),
            rule,
            SectorCount(16),
        )
        .reads
    )
    assert backend.log[:1] == [(item.start, item.count) for item in window]
    assert backend.log[1:] == [(20, 2), (22, 4), (26, 3)]
    assert len(delivered) == 3
    assert {block.acquisition_id for block in delivered} == {1}
    for block in delivered:
        assert block.fresh
        assert (
            block.pcm
            == backend.raw[block.start * 2352 : block.start * 2352 + len(block.pcm)]
        )


@pytest.mark.parametrize("grouped", [False, True])
@pytest.mark.parametrize("failure", ["read", "short", "cancel"])
def test_partial_small_packet_displacement_never_reuses_a_successful_prefix(
    grouped: bool, failure: str
) -> None:
    backend = PacketLimitedBackend(4)
    cancel = CancellationToken()
    rule = replace(
        backend.cache_rule(),
        eviction_sectors=SectorCount(16),
        max_read_sectors=SectorCount(4),
    )
    drive = (
        HardwareService(backend)
        .load(backend.info.identifier, cancel)
        .with_cache_rule(rule)
    )
    if failure == "read":
        backend.fail_at = 2
    elif failure == "short":
        backend.short_at = 2
    else:
        backend.after_read = lambda: cancel.cancel() if len(backend.log) == 2 else None
    delivered: list[ReadBlock] = []

    with drive.open(drive.layout.media_id) as session:
        assert isinstance(session, HardwareSession)

        def read(token: CancellationToken) -> None:
            if grouped:
                session.read_group(
                    REQUESTS,
                    token,
                    bypass_cache=True,
                    before_read=lambda _: None,
                    received=lambda _, block: delivered.append(block),
                )
            else:
                delivered.append(
                    session.read(
                        SectorAddress(20), SectorCount(4), token, bypass_cache=True
                    )
                )

        with pytest.raises(JobCancelled if failure == "cancel" else DeviceError):
            read(cancel)
        assert backend.log and len(backend.log) == 2
        assert not delivered
        failed_start, failed_count = backend.log[-1]
        backend.fail_at = backend.short_at = None
        backend.after_read = lambda: None
        before = len(backend.log)
        read(CancellationToken())

    target_count = len(REQUESTS) if grouped else 1
    cleared = backend.log[before:-target_count]
    assert sum(count for _, count in cleared) == 16
    assert all(count <= 4 for _, count in cleared)
    if failure != "cancel":
        assert all(
            count < failed_count
            or start + count <= failed_start
            or start >= failed_start + failed_count
            for start, count in cleared
        )
    assert {block.acquisition_id for block in delivered} == {1}
    assert all(block.fresh for block in delivered)


@pytest.mark.parametrize("grouped", [False, True])
def test_cache_transfer_failures_shrink_without_hidden_retries(grouped: bool) -> None:
    backend = PacketLimitedBackend(2)
    backend.corrupt_first.add(20)
    expected = backend.raw[20 * 2352 : 21 * 2352]
    assert backend.sector(20) != expected
    token = CancellationToken()
    rule = replace(backend.cache_rule(), eviction_sectors=SectorCount(16))
    drive = (
        HardwareService(backend)
        .load(backend.info.identifier, token)
        .with_cache_rule(rule)
    )
    delivered: list[ReadBlock] = []
    requests = (
        ReadRequest(SectorAddress(20), SectorCount(1)),
        ReadRequest(SectorAddress(21), SectorCount(1)),
    )
    with drive.open(drive.layout.media_id) as session:
        assert isinstance(session, HardwareSession)

        def read() -> None:
            if grouped:
                session.read_group(
                    requests,
                    token,
                    bypass_cache=True,
                    before_read=lambda _: None,
                    received=lambda _, block: delivered.append(block),
                )
            else:
                delivered.append(
                    session.read(
                        SectorAddress(20), SectorCount(1), token, bypass_cache=True
                    )
                )

        for size in (16, 16, 8, 8, 4, 4):
            before = len(backend.log)
            with pytest.raises(DeviceError) as failed:
                read()
            assert failed.value.code == DeviceErrorCode.READ_FAILED
            assert len(backend.log) == before + 1
            assert backend.log[-1][1] == size
            assert not delivered
        before = len(backend.log)
        read()

    target_commands = len(requests) if grouped else 1
    assert sum(count for _, count in backend.log[before:-target_commands]) == 16
    assert all(count == 2 for _, count in backend.log[before:-target_commands])
    assert delivered[0].pcm == expected
    assert all(block.fresh and block.acquisition_id == 1 for block in delivered)
    assert backend.physical_reads[20] == 2


def test_small_audio_requests_keep_efficient_clearing_after_target_failure() -> None:
    backend = PacketLimitedBackend(64)
    token = CancellationToken()
    rule = replace(backend.cache_rule(), eviction_sectors=SectorCount(16))
    drive = (
        HardwareService(backend)
        .load(backend.info.identifier, token)
        .with_cache_rule(rule)
    )
    backend.fail_at = 2  # Clearing succeeds; the requested audio command fails.
    with drive.open(drive.layout.media_id) as session:
        with pytest.raises(DeviceError):
            session.read(SectorAddress(20), SectorCount(1), token, bypass_cache=True)
        backend.fail_at = None
        result = session.read(
            SectorAddress(20), SectorCount(1), token, bypass_cache=True
        )

    assert [count for _, count in backend.log] == [16, 1, 16, 1]
    assert result.fresh and result.acquisition_id == 1
    assert result.pcm == backend.raw[20 * 2352 : 21 * 2352]


def test_smaller_clearing_revisits_failed_ranges_when_both_nearby_windows_failed() -> (
    None
):
    backend = PacketLimitedBackend(64)
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    rule = replace(
        backend.cache_rule(),
        eviction_sectors=SectorCount(16),
        read_ahead_sectors=SectorCount(0),
    )
    target = SectorRead(SectorAddress(20), SectorCount(8))
    failed = tuple(
        SectorRead(SectorAddress(start), SectorCount(count))
        for start, count in ((0, 16), (16, 4), (28, 16), (44, 16), (60, 12))
    )
    smaller = (
        cache_planner(failed=failed)
        .plan(drive.layout, target, rule, SectorCount(8))
        .reads
    )
    assert sum(read.count for read in smaller) == 16
    for read in smaller:
        for prior in failed:
            if read.start < prior.end and prior.start < read.end:
                assert read.count < prior.count
