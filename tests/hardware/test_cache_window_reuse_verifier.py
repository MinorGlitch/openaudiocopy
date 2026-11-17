"""Independent lifecycle checks for successful cache-window location hints."""

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import CachePreparationError, DeviceError
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.session import HardwareSession

from .cache_fakes import CachedBackend, cache_planner


def test_interrupted_reused_window_restarts_its_entire_eviction() -> None:
    backend = CachedBackend(capacity=12)
    backend.fail_at = 1
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    drive = drive.with_cache_rule(backend.cache_rule())
    with drive.open(drive.layout.media_id) as session:
        with pytest.raises(CachePreparationError):
            session.read(SectorAddress(30), SectorCount(1), token, bypass_cache=True)
        first = session.read(
            SectorAddress(30), SectorCount(1), token, bypass_cache=True
        )
        first_clearing = backend.log[-3:-1]
        assert sum(count for _, count in first_clearing) == 12
        assert first.acquisition_id == 1

        interrupted_at = len(backend.log)
        backend.after_read = token.cancel
        with pytest.raises(JobCancelled):
            session.read(SectorAddress(31), SectorCount(1), token, bypass_cache=True)
        assert len(backend.log) == interrupted_at + 1
        assert backend.log[-1] == first_clearing[0]
        backend.after_read = lambda: None
        retry_at = len(backend.log)
        result = session.read(
            SectorAddress(31), SectorCount(1), CancellationToken(), bypass_cache=True
        )

    assert backend.log[retry_at:-1] == first_clearing
    assert result.fresh and result.acquisition_id == 2
    assert result.pcm == backend.raw[31 * 2352 : 32 * 2352]
    assert backend.physical_reads[31] == 1


def test_failed_reused_window_is_forgotten_but_target_failure_keeps_location() -> None:
    backend = CachedBackend(capacity=3)
    backend.fail_at = 1
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    drive = drive.with_cache_rule(backend.cache_rule())
    with drive.open(drive.layout.media_id) as session:
        assert isinstance(session, HardwareSession)
        with pytest.raises(CachePreparationError):
            session.read(SectorAddress(10), SectorCount(1), token, bypass_cache=True)
        session.read(SectorAddress(10), SectorCount(1), token, bypass_cache=True)
        successful = session._cache_planner.readable_ranges
        assert successful

        backend.fail_at = len(backend.log) + 2
        with pytest.raises(DeviceError) as target_failure:
            session.read(SectorAddress(11), SectorCount(1), token, bypass_cache=True)
        assert not isinstance(target_failure.value, CachePreparationError)
        assert session._cache_planner.readable_ranges == successful

        backend.fail_at = len(backend.log) + 1
        with pytest.raises(CachePreparationError):
            session.read(SectorAddress(11), SectorCount(1), token, bypass_cache=True)
        assert not session._cache_planner.readable_ranges
        before = len(backend.log)
        block = session.read(
            SectorAddress(11), SectorCount(1), token, bypass_cache=True
        )
    assert backend.log[before] != (successful[0].start, successful[0].count)
    assert block.fresh and block.acquisition_id == 2
    assert block.pcm == backend.raw[11 * 2352 : 12 * 2352]


def test_successful_clearing_location_is_released_in_unaffected_disc_regions() -> None:
    from openaudiocopy.devices.hardware.cache import SectorRead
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
