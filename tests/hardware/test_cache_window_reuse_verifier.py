"""Independent lifecycle checks for successful cache-window location hints."""

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import CachePreparationError, DeviceError
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.cache import SectorRead
from openaudiocopy.devices.hardware.session import HardwareSession

from .cache_fakes import CachedBackend, cache_planner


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
    from openaudiocopy.devices.hardware.capabilities import CacheMethod, CacheRule

    from .test_cache_failure_recovery import large_layout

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
