"""Successful clearing locations survive moving recovery targets, not freshness."""

from dataclasses import replace

import pytest
from support.cache import large_layout
from support.scripted_drive import (
    CachedBackend,
    CachedConnection,
    FifoBackend,
    cache_planner,
)

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import (
    AudioDrive,
    CachePreparationError,
    DeviceError,
    DeviceErrorCode,
)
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


def test_interrupted_reused_window_restarts_its_entire_eviction() -> None:
    backend = CachedBackend(capacity=12)
    backend.fail_at = 1
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    drive = drive.with_cache_rule(backend.cache_rule())
    with drive.open(drive.layout.media_id) as session:
        first = session.read(
            SectorAddress(30), SectorCount(1), token, bypass_cache=True
        )
        # The first packet before the target failed, and the acquisition read
        # the twelve sectors after it.
        assert backend.log[0] == (18, 8)
        first_clearing = backend.log[-3:-1]
        assert first_clearing == [(31, 8), (39, 4)]
        assert first.acquisition_id == 1

        # Sector 29 needs clearing only once the session has returned it.
        session.read(SectorAddress(29), SectorCount(1), token)
        assert backend.physical_reads[29] == 1

        interrupted_at = len(backend.log)
        backend.after_read = token.cancel
        with pytest.raises(JobCancelled):
            session.read(SectorAddress(29), SectorCount(1), token, bypass_cache=True)
        assert len(backend.log) == interrupted_at + 1
        assert backend.log[-1] == first_clearing[0]
        backend.after_read = lambda: None
        retry_at = len(backend.log)
        result = session.read(
            SectorAddress(29), SectorCount(1), CancellationToken(), bypass_cache=True
        )

    assert backend.log[retry_at:-1] == first_clearing
    assert result.fresh and result.acquisition_id == 2
    assert result.pcm == backend.raw[29 * 2352 : 30 * 2352]
    # The interrupted attempt never read the target; the retry read it anew.
    assert backend.physical_reads[29] == 2


def test_failed_reused_window_is_forgotten_but_target_failure_keeps_location() -> None:
    backend = CachedBackend(capacity=3)
    backend.fail_at = 1
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    drive = drive.with_cache_rule(backend.cache_rule())
    with drive.open(drive.layout.media_id) as session:
        assert isinstance(session, HardwareSession)
        session.read(SectorAddress(10), SectorCount(1), token, bypass_cache=True)
        assert backend.log == [(7, 3), (11, 3), (10, 1)]
        successful = session._cache_planner.readable_ranges
        assert successful == (SectorRead(SectorAddress(11), SectorCount(3)),)

        # Each new read of sector 9 below is cleared because the session
        # returned that sector from the cache just before it.
        session.read(SectorAddress(9), SectorCount(1), token)
        backend.fail_at = len(backend.log) + 2
        with pytest.raises(DeviceError) as target_failure:
            session.read(SectorAddress(9), SectorCount(1), token, bypass_cache=True)
        assert not isinstance(target_failure.value, CachePreparationError)
        assert backend.log[-2:] == [(11, 3), (9, 1)]
        assert session._cache_planner.readable_ranges == successful

        # The reused window fails next. The same acquisition forgets it and
        # reads the sectors before the target one at a time, because the first
        # failure covered them.
        session.read(SectorAddress(9), SectorCount(1), token)
        backend.fail_at = len(backend.log) + 1
        before = len(backend.log)
        block = session.read(SectorAddress(9), SectorCount(1), token, bypass_cache=True)
        readable = session._cache_planner.readable_ranges

    assert backend.log[before:] == [(11, 3), (6, 1), (7, 1), (8, 1), (9, 1)]
    assert not any(region.overlaps(successful[0]) for region in readable)
    assert block.fresh and block.acquisition_id == 2
    assert block.pcm == backend.raw[9 * 2352 : 10 * 2352]


def test_successful_clearing_location_is_released_in_unaffected_disc_regions() -> None:
    from support.cache import large_layout

    from openaudiocopy.devices.hardware.capabilities import CacheMethod, CacheRule

    rule = CacheRule(CacheMethod.DISPLACE, SectorCount(512), SectorCount(32))
    target = SectorRead(SectorAddress(200_000), SectorCount(64))
    failures = (SectorRead(SectorAddress(19_800), SectorCount(64)),)
    expected = (
        cache_planner(failed=failures)
        .plan(large_layout(), target, rule, SectorCount(64))
        .reads
    )
    actual = (
        cache_planner(
            readable=(SectorRead(SectorAddress(18000), SectorCount(512)),),
            failed=failures,
        )
        .plan(large_layout(), target, rule, SectorCount(64))
        .reads
    )
    assert actual == expected
    assert abs(actual[-1].end - target.start) < 1024


def prepare(backend: CachedBackend) -> tuple[AudioDrive, CancellationToken]:
    token = CancellationToken()
    backend.fail_at = 1
    rule = replace(backend.cache_rule(), eviction_sectors=SectorCount(16))
    drive = HardwareService(backend).load(backend.info.identifier, token)
    return drive.with_cache_rule(rule), token


def establish_window(session: HardwareSession, token: CancellationToken) -> None:
    """Fail the window before sector 50 once, so the one after it is remembered."""
    block = session.read(SectorAddress(50), SectorCount(1), token, bypass_cache=True)
    assert block.fresh and block.acquisition_id == 1
    assert session._cache_planner.readable_ranges == (
        SectorRead(SectorAddress(53), SectorCount(16)),
    )


def test_preferred_window_releases_at_failed_region_boundary() -> None:
    backend = CachedBackend(capacity=8, read_ahead=2)
    drive, _ = prepare(backend)
    rule = replace(backend.cache_rule(), eviction_sectors=SectorCount(16))
    previous = SectorRead(SectorAddress(2), SectorCount(16))
    failure = SectorRead(SectorAddress(23), SectorCount(8))
    starts = []
    for target in (48, 49):
        reads = (
            cache_planner(readable=(previous,), failed=(failure,))
            .plan(
                drive.layout,
                SectorRead(SectorAddress(target), SectorCount(1)),
                rule,
                SectorCount(8),
            )
            .reads
        )
        assert sum(read.count for read in reads) == 16
        starts.append(reads[0].start)

    # The window before sector 49 begins where the failed read ends, so the
    # ordinary choice applies again.
    assert starts == [2, 31]


@pytest.mark.parametrize("fifo", [False, True])
@pytest.mark.parametrize("resident", [0, 1, 4, 7])
def test_reused_window_evicts_partly_resident_fifo_and_lru_audio(
    fifo: bool, resident: int
) -> None:
    backend_type = FifoBackend if fifo else CachedBackend
    backend = backend_type(capacity=8, read_ahead=2)
    drive, token = prepare(backend)
    with drive.open(drive.layout.media_id) as session:
        assert isinstance(session, HardwareSession)
        establish_window(session, token)
        clearing = backend.log[-3:-1]
        assert sum(count for _, count in clearing) == 16
        window_start = clearing[0][0]

        for index, target in enumerate((32, 40, 48)):
            acquisition = 2 + index * 2
            backend.corrupt_first.add(target)
            expected = backend.raw[target * 2352 : (target + 1) * 2352]
            # Clearing is owed only to audio the session has returned, so the
            # damaged first read reaches the caller through the session.
            returned = session.read(SectorAddress(target), SectorCount(1), token)
            assert returned.pcm != expected and not returned.fresh

            # The drive holds the start of the clearing window and that copy.
            backend.cache.clear()
            for position in range(window_start, window_start + resident):
                backend.sector(position)
            backend.cache[target] = returned.pcm
            initial_physical = backend.physical_reads[target]
            previous_commands = len(backend.log)
            delivered = session.read(
                SectorAddress(target), SectorCount(1), token, bypass_cache=True
            )
            assert backend.log[previous_commands : previous_commands + 2] == clearing
            assert len(backend.log) - previous_commands == 3
            assert delivered.pcm == expected
            assert backend.physical_reads[target] > initial_physical
            assert delivered.fresh
            assert delivered.acquisition_id == acquisition

            # The immediately repeated read must physically acquire target audio
            # again, although the previous clearing window is already cached.
            initial_physical = backend.physical_reads[target]
            repeated = session.read(
                SectorAddress(target), SectorCount(1), token, bypass_cache=True
            )
            assert repeated.pcm == expected and repeated.fresh
            assert repeated.acquisition_id == acquisition + 1
            assert backend.physical_reads[target] > initial_physical


@pytest.mark.parametrize("failure", ["short", "read", "cancel", "media"])
def test_incomplete_reused_window_never_delivers_audio_or_freshness(
    failure: str,
) -> None:
    backend = FifoBackend(capacity=8, read_ahead=2)
    drive, token = prepare(backend)
    with drive.open(drive.layout.media_id) as session:
        assert isinstance(session, HardwareSession)
        establish_window(session, token)
        # A new read of sector 40 is cleared once the session has returned it.
        session.read(SectorAddress(40), SectorCount(1), token)
        assert backend.physical_reads[40] == 1

        before = len(backend.log)
        failure_at = before + 2
        original_snapshot = backend.snapshot
        if failure == "read":
            backend.fail_at = failure_at
        elif failure == "short":
            backend.short_at = failure_at
        else:

            def interrupt() -> None:
                if len(backend.log) != failure_at:
                    return
                if failure == "cancel":
                    token.cancel()
                else:
                    backend.snapshot = replace(
                        backend.snapshot, generation="other-insertion"
                    )

            backend.after_read = interrupt

        if failure in ("read", "short"):
            # The second packet of the reused window fails. The same
            # acquisition reads the sixteen sectors after the target whole.
            block = session.read(
                SectorAddress(40), SectorCount(1), token, bypass_cache=True
            )
            assert backend.log[before:] == [
                (53, 8),
                (61, 8),
                (43, 8),
                (51, 8),
                (40, 1),
            ]
            # The new window joins the packet that the failed one left.
            assert session._cache_planner.readable_ranges == (
                SectorRead(SectorAddress(43), SectorCount(18)),
            )
            assert block.fresh and block.acquisition_id == 2
            assert block.pcm == backend.raw[40 * 2352 : 41 * 2352]
            assert backend.physical_reads[40] == 2
            return

        with pytest.raises(JobCancelled if failure == "cancel" else DeviceError):
            session.read(SectorAddress(40), SectorCount(1), token, bypass_cache=True)
        assert len(backend.log) == failure_at
        assert backend.physical_reads[40] == 1
        backend.fail_at = backend.short_at = None
        backend.after_read = lambda: None
        backend.snapshot = original_snapshot
        before = len(backend.log)
        if failure == "media":
            with pytest.raises(DeviceError) as changed:
                session.read(
                    SectorAddress(40),
                    SectorCount(1),
                    CancellationToken(),
                    bypass_cache=True,
                )
            assert changed.value.code == DeviceErrorCode.MEDIA_CHANGED
            assert len(backend.log) == before
        else:
            block = session.read(
                SectorAddress(40),
                SectorCount(1),
                CancellationToken(),
                bypass_cache=True,
            )
            assert sum(count for _, count in backend.log[before:-1]) == 16
            assert block.fresh and block.acquisition_id == 2
            assert block.pcm == backend.raw[40 * 2352 : 41 * 2352]
            assert backend.physical_reads[40] == 2
