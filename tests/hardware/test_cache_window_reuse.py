"""Successful clearing locations survive moving recovery targets, not freshness."""

from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, TrackKind
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.cache import (
    CacheDirection,
    CachePlanner,
    SectorRead,
)
from openaudiocopy.devices.hardware.capabilities import CacheMethod, CacheRule
from openaudiocopy.devices.hardware.interfaces import AudioTransfer
from openaudiocopy.devices.hardware.session import HardwareSession

from .cache_fakes import CachedBackend, CachedConnection, cache_planner
from .test_cache_failure_recovery import large_layout


class ScatteredDamageConnection(CachedConnection):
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
        if any(start <= bad < start + count for bad in (12, 16, 28, 32, 44, 48)):
            self.source.log.append((start, count))
            raise DeviceError(DeviceErrorCode.READ_FAILED, "Unreadable clearing audio")
        return super().read_audio(
            start, count, cancel, bypass_cache=bypass_cache, c2=c2
        )


class ScatteredDamageBackend(CachedBackend):
    def connect(
        self, identifier: str, cancel: CancellationToken
    ) -> ScatteredDamageConnection:
        cancel.check()
        assert identifier == self.info.identifier
        connection = ScatteredDamageConnection(self)
        self.connections.append(connection)
        return connection


def test_moving_targets_do_not_rediscover_surrounding_cache_damage() -> None:
    backend = ScatteredDamageBackend(capacity=3)
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    drive = drive.with_cache_rule(backend.cache_rule())
    with drive.open(drive.layout.media_id) as session:
        acquisition = 0
        for target in (18, 17, 15, 14):
            # Only the repeat of a target reads audio the session has returned.
            for _ in range(2):
                acquisition += 1
                result = session.read(
                    SectorAddress(target), SectorCount(1), token, bypass_cache=True
                )
                assert result.pcm == backend.raw[target * 2352 : (target + 1) * 2352]
                assert result.fresh and result.acquisition_id == acquisition

    # Only the first acquisition meets the damage before its target. It and
    # every repeated read clear the cache with the three sectors after sector
    # 18, although damage lies on both sides of sectors 15 and 14.
    assert backend.log == [
        (15, 3),
        (19, 3),
        (18, 1),
        (19, 3),
        (18, 1),
        (17, 1),
        (19, 3),
        (17, 1),
        (15, 1),
        (19, 3),
        (15, 1),
        (14, 1),
        (19, 3),
        (14, 1),
    ]


@pytest.mark.parametrize("target", [20_000, 20_003, 20_064, 20_128])
@pytest.mark.parametrize("count", [1, 3, 64, 512])
def test_moving_recovery_keeps_successful_complete_window(
    target: int, count: int
) -> None:
    rule = CacheRule(CacheMethod.DISPLACE, SectorCount(512), SectorCount(32))
    completed = SectorRead(SectorAddress(18_000), SectorCount(512))
    reads = (
        cache_planner(
            readable=(completed,),
            failed=(SectorRead(SectorAddress(19800), SectorCount(64)),),
        )
        .plan(
            large_layout(),
            SectorRead(SectorAddress(target), SectorCount(count)),
            rule,
            SectorCount(64),
        )
        .reads
    )
    assert reads[0].start == completed.start
    assert reads[-1].end == completed.end
    assert len(reads) == 8
    assert all(read.count == 64 for read in reads)


@pytest.mark.parametrize(
    "completed",
    [
        SectorRead(SectorAddress(19_457), SectorCount(512)),  # Read-ahead overlap.
        SectorRead(SectorAddress(19_800), SectorCount(512)),  # Target overlap.
        SectorRead(SectorAddress(-1), SectorCount(512)),
        SectorRead(SectorAddress(299_900), SectorCount(512)),
        SectorRead(SectorAddress(18_000), SectorCount(511)),
    ],
)
def test_previous_window_must_fit_current_rule_and_protected_audio(
    completed: SectorRead,
) -> None:
    rule = CacheRule(CacheMethod.DISPLACE, SectorCount(512), SectorCount(32))
    target = SectorRead(SectorAddress(20_000), SectorCount(64))
    failed = (SectorRead(SectorAddress(19_800), SectorCount(64)),)
    expected = (
        cache_planner(failed=failed)
        .plan(large_layout(), target, rule, SectorCount(64))
        .reads
    )
    assert (
        cache_planner(readable=(completed,), failed=failed)
        .plan(large_layout(), target, rule, SectorCount(64))
        .reads
        == expected
    )


@pytest.mark.parametrize("failure", [1, 64])
def test_failed_previous_window_cannot_override_a_healthy_one(failure: int) -> None:
    completed = SectorRead(SectorAddress(18_000), SectorCount(512))
    reads = (
        cache_planner(
            readable=(completed,),
            failed=(SectorRead(completed.start, SectorCount(failure)),),
        )
        .plan(
            large_layout(),
            SectorRead(SectorAddress(20000), SectorCount(1)),
            CacheRule(CacheMethod.DISPLACE, SectorCount(512), SectorCount(32)),
            SectorCount(64),
        )
        .reads
    )
    assert reads[0].start != completed.start
    assert len(reads) == 8


def test_previous_window_does_not_override_direction_or_healthy_nearby_reads() -> None:
    layout = large_layout()
    target = SectorRead(SectorAddress(20_000), SectorCount(1))
    rule = CacheRule(CacheMethod.DISPLACE, SectorCount(512), SectorCount(32))
    previous = SectorRead(SectorAddress(18_000), SectorCount(512))
    assert (
        cache_planner(readable=(previous,))
        .plan(layout, target, rule, SectorCount(64))
        .reads
        == CachePlanner().plan(layout, target, rule, SectorCount(64)).reads
    )
    reads = (
        cache_planner(
            readable=(previous,),
            failed=(SectorRead(SectorAddress(19000), SectorCount(64)),),
        )
        .plan(layout, target, rule, SectorCount(64), direction=CacheDirection.AFTER)
        .reads
    )
    assert reads[0].start >= target.end + 32

    distant = SectorRead(SectorAddress(200_000), SectorCount(1))
    failed = (SectorRead(SectorAddress(20_600), SectorCount(64)),)
    assert (
        cache_planner(readable=(previous,), failed=failed)
        .plan(layout, distant, rule, SectorCount(64))
        .reads
        == CachePlanner().plan(layout, distant, rule, SectorCount(64)).reads
    )


def test_previous_window_cannot_cross_data_tracks() -> None:
    layout = DiscLayout(
        "mixed",
        (
            DiscTrack(1, SectorAddress(0), SectorAddress(1000)),
            DiscTrack(2, SectorAddress(1000), SectorAddress(2000), TrackKind.DATA),
            DiscTrack(3, SectorAddress(2000), SectorAddress(4000)),
        ),
        SectorAddress(4000),
    )
    reads = (
        cache_planner(
            readable=(SectorRead(SectorAddress(900), SectorCount(512)),),
            failed=(SectorRead(SectorAddress(2100), SectorCount(64)),),
        )
        .plan(
            layout,
            SectorRead(SectorAddress(2500), SectorCount(1)),
            CacheRule(CacheMethod.DISPLACE, SectorCount(512)),
            SectorCount(64),
        )
        .reads
    )
    assert all(read.end <= 1000 or read.start >= 2000 for read in reads)


def test_session_rereads_successful_window_for_each_moving_acquisition() -> None:
    backend = CachedBackend(capacity=3)
    backend.fail_at = 1
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    drive = drive.with_cache_rule(backend.cache_rule())
    with drive.open(drive.layout.media_id) as session:
        assert isinstance(session, HardwareSession)
        first = session.read(
            SectorAddress(10), SectorCount(1), token, bypass_cache=True
        )
        assert first.acquisition_id == 1
        # The window before the target failed; the one after it succeeded.
        assert backend.log == [(7, 3), (11, 3), (10, 1)]
        clearing = backend.log[-2]

        for acquisition, target in enumerate((9, 7), start=2):
            backend.corrupt_first.add(target)
            expected = backend.raw[target * 2352 : (target + 1) * 2352]
            # The session returns the damaged first read from the cache, so a
            # new read of the target has to be cleared.
            cached = session.read(SectorAddress(target), SectorCount(1), token)
            assert cached.pcm != expected and not cached.fresh
            before = len(backend.log)
            received = session.read(
                SectorAddress(target), SectorCount(1), token, bypass_cache=True
            )
            assert backend.log[before] == clearing
            assert len(backend.log) - before == 2
            assert received.pcm == expected
            assert backend.physical_reads[target] == 2
            assert received.fresh
            assert received.acquisition_id == acquisition

    # A new session has no clearing history to reuse.
    before = len(backend.log)
    with drive.open(drive.layout.media_id) as session:
        session.read(SectorAddress(46), SectorCount(1), token, bypass_cache=True)
    assert backend.log[before] == (43, 3)


def test_preferred_window_uses_current_native_and_configured_packet_limits() -> None:
    rule = CacheRule(CacheMethod.DISPLACE, SectorCount(512), SectorCount(32))
    for native, configured in ((64, 8), (4, 64)):
        reads = (
            cache_planner(
                readable=(SectorRead(SectorAddress(18000), SectorCount(512)),),
                failed=(SectorRead(SectorAddress(21000), SectorCount(64)),),
            )
            .plan(
                large_layout(),
                SectorRead(SectorAddress(20000), SectorCount(1)),
                replace(rule, max_read_sectors=SectorCount(configured)),
                SectorCount(native),
            )
            .reads
        )
        assert sum(read.count for read in reads) == 512
        assert all(read.count <= min(native, configured) for read in reads)
