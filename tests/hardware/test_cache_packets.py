"""Cache clearing uses its own transfer limit and always completes the window."""

from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import (
    CachePreparationError,
    DeviceError,
    DeviceErrorCode,
    ReadBlock,
)
from openaudiocopy.core.extraction.secure.reader import SecureReader
from openaudiocopy.core.models.recovery import (
    RecoveryQuality,
    RecoveryStatus,
    SecureSettings,
)
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.cache import CachePlanner, SectorRead
from openaudiocopy.devices.hardware.detection.model import (
    DriveOptions,
    DriveRecord,
)
from openaudiocopy.devices.hardware.detection.run import detect
from openaudiocopy.devices.hardware.detection.strategy import (
    MIN_EVICTION_SECTORS,
    configure,
)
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


def read_damaged_sectors(
    packet: int,
) -> tuple[PacketLimitedBackend, bytes, SecureReader]:
    """Read sectors 20 to 28, each wrong on its first physical read, at Low."""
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
            SecureSettings(bypass_cache=True, quality=RecoveryQuality.LOW),
        )
        result = reader.read(SectorAddress(20), SectorCount(8), cancel)

    return backend, result.pcm, reader


def test_secure_reading_recovers_while_cache_clearing_finds_its_packet_limit() -> None:
    backend, pcm, reader = read_damaged_sectors(packet=8)

    # The drive rejects the sixteen-sector clearing packet on each side of the
    # block, and the first acquisition then clears the cache in eights, so no
    # command is lost. The first ordinary read is wrong and the second is not,
    # which costs one round of sixteen.
    assert pcm == backend.raw[20 * 2352 : 28 * 2352]
    assert reader.report.status == RecoveryStatus.RECOVERED
    assert reader.report.read_commands == 2 + 16
    assert reader.report.read_errors == 0
    assert reader.report.nonfresh_reads == 0
    assert not reader.report.suspicious_ranges
    assert all(backend.physical_reads[position] == 18 for position in range(20, 28))
    assert backend.log[:5] == [(2, 16), (30, 16), (2, 8), (10, 8), (20, 8)]
    assert [count for _, count in backend.log if count > 8] == [16, 16]


@pytest.mark.parametrize(
    ("packet", "lost_to_clearing"),
    [
        # An acquisition gives up after three failed clearing windows, and the
        # packet halves where one has failed. The first acquisition is lost to
        # packets of 16, 16 and 8. The second tries 8 and then 4, which a drive
        # that takes four sectors accepts. One that takes three loses that
        # acquisition too, to 8, 4 and 4, before clearing reaches two, so the
        # audio command of neither ordinary read is sent. No drive here has
        # both ordinary audio commands sent.
        (3, 2),
        (4, 1),
        (6, 1),
    ],
)
def test_audio_commands_above_the_true_packet_limit_fail_before_reading_by_sector(
    packet: int, lost_to_clearing: int
) -> None:
    backend, pcm, reader = read_damaged_sectors(packet)

    block = range(20, 28)
    ordinary_reads = 2
    round_reads = 16
    # A block whose reads keep failing leaves a round after this many of them.
    unreadable_reads = 3

    # The drive advertises 64 sectors but rejects the eight-sector audio
    # command every time. The hardware layer does not resize it. An ordinary
    # read lost to clearing says nothing about that command, so the block is
    # not read by sector straight away: it is reread, and leaves its only
    # round after three failed rereads. Every read of it fails, at the
    # advertised size wherever clearing let the command be sent.
    assert lost_to_clearing > 0
    block_commands = ordinary_reads + unreadable_reads
    over_the_block = [
        (start, count)
        for start, count in backend.log
        if start < block.stop and start + count > block.start and count > 1
    ]
    assert over_the_block == [(20, 8)] * (block_commands - lost_to_clearing)
    assert reader.report.read_errors == block_commands

    # The reader then reads the block sector by sector, which the drive
    # accepts. Each sector is wrong on its first read and right on its
    # second, which costs one round, and the eight are reread together.
    sector_commands = len(block) * (ordinary_reads + round_reads)
    assert pcm == backend.raw[20 * 2352 : 28 * 2352]
    assert reader.report.status == RecoveryStatus.RECOVERED
    assert reader.report.read_commands == block_commands + sector_commands
    assert reader.report.nonfresh_reads == 0
    assert reader.report.reread_ranges == (
        SampleRange(SampleFramePosition(20 * 588), SampleFramePosition(28 * 588)),
    )
    assert not reader.report.suspicious_ranges
    assert all(
        backend.physical_reads[position] == ordinary_reads + round_reads
        for position in block
    )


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
@pytest.mark.parametrize("target", [100, 1000, 3950])
@pytest.mark.parametrize("c2", [False, True])
def test_smaller_cache_packets_preserve_directional_read_ahead_bounds(
    packet: int, target: int, c2: bool
) -> None:
    backend = BufferedBackend(prefetch=64)
    cancel = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, cancel)
    result = detect(drive, cancel, clock=backend.clock)
    cache = result.cache
    assert cache.rule is not None
    assert cache.rule.read_ahead_sectors >= 64
    options = DriveOptions(use_c2=c2)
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
    # Reading clears with the measured extent, or the floor when that is smaller.
    cleared = max(cache.rule.eviction_sectors, MIN_EVICTION_SECTORS)
    assert sum(count for _, count in backend.log[:-1]) == cleared
    if target == 100:
        # Too little audio precedes the target for a window and its read-ahead.
        assert all(start > target for start, _ in backend.log[:-1])
    else:
        assert all(start < target for start, _ in backend.log[:-1])


@pytest.mark.parametrize("failure", ["read", "short", "cancel"])
def test_partial_small_packet_displacement_never_reuses_a_successful_prefix(
    failure: str,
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

    with drive.open(drive.layout.media_id) as session:
        assert isinstance(session, HardwareSession)

        def read(token: CancellationToken) -> ReadBlock:
            return session.read(
                SectorAddress(20), SectorCount(4), token, bypass_cache=True
            )

        if failure == "cancel":
            with pytest.raises(JobCancelled):
                read(cancel)
            assert len(backend.log) == 2
            backend.after_read = lambda: None
            delivered = read(CancellationToken())
        else:
            # The second clearing packet fails. The same acquisition then
            # reads a complete window; the first packet counts for nothing.
            delivered = read(cancel)
        failed_start, failed_count = backend.log[1]

    cleared = backend.log[2:-1]
    assert sum(count for _, count in cleared) == 16
    assert all(count <= 4 for _, count in cleared)
    if failure != "cancel":
        assert all(
            count < failed_count
            or start + count <= failed_start
            or start >= failed_start + failed_count
            for start, count in cleared
        )
    assert delivered.acquisition_id == 1
    assert delivered.fresh


def test_cache_transfer_failures_shrink_without_hidden_retries() -> None:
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
    with drive.open(drive.layout.media_id) as session:
        assert isinstance(session, HardwareSession)

        def read() -> ReadBlock:
            return session.read(
                SectorAddress(20), SectorCount(1), token, bypass_cache=True
            )

        # Each acquisition tries three windows, alternating between the two
        # beside the target and halving the packet where one has failed. The
        # drive accepts nothing above two sectors, so two acquisitions fail.
        for sizes in ([16, 16, 8], [8, 4, 4]):
            before = len(backend.log)
            with pytest.raises(CachePreparationError) as failed:
                read()
            assert failed.value.code == DeviceErrorCode.READ_FAILED
            assert [count for _, count in backend.log[before:]] == sizes
        before = len(backend.log)
        delivered = read()

    assert sum(count for _, count in backend.log[before:-1]) == 16
    assert all(count == 2 for _, count in backend.log[before:-1])
    assert delivered.pcm == expected
    assert delivered.fresh and delivered.acquisition_id == 1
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
        repeated = session.read(
            SectorAddress(20), SectorCount(1), token, bypass_cache=True
        )

    # The failed command returned no audio, so the next attempt needs no new
    # window. The repeat does, and the failure of a one-sector audio command
    # has not shrunk its packet.
    assert backend.log == [(2, 16), (20, 1), (20, 1), (2, 16), (20, 1)]
    assert result.fresh and result.acquisition_id == 1
    assert result.pcm == backend.raw[20 * 2352 : 21 * 2352]
    assert repeated.fresh and repeated.acquisition_id == 2
    assert repeated.pcm == result.pcm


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
