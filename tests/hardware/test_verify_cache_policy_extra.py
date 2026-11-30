"""Independent final-verifier probes for configured cache acquisitions."""

from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.capabilities import (
    CacheMethod,
    CacheRule,
)
from openaudiocopy.devices.hardware.interfaces import AudioTransfer

from .cache_fakes import CachedBackend, CachedConnection
from .fakes import FakeConnection


@pytest.mark.parametrize("failure", ["short", "read", "cancel"])
def test_failed_target_after_complete_flush_does_not_consume_freshness_id(
    failure: str,
) -> None:
    backend = CachedBackend(capacity=12)
    token = CancellationToken()
    drive = (
        HardwareService(backend)
        .load(backend.info.identifier, token)
        .with_cache_rule(backend.cache_rule())
    )

    def fail_target() -> None:
        if backend.log[-1] != (10, 1):
            return
        if failure == "short":
            backend.short_at = len(backend.log)
        elif failure == "read":
            raise DeviceError(DeviceErrorCode.READ_FAILED, "Target read failed")
        else:
            token.cancel()

    backend.after_read = fail_target

    with drive.open(drive.layout.media_id) as session:
        with pytest.raises(JobCancelled if failure == "cancel" else DeviceError):
            session.read(SectorAddress(10), SectorCount(1), token, bypass_cache=True)
        first_attempt = tuple(backend.log)
        assert first_attempt[-1] == (10, 1)
        assert sum(count for _, count in first_attempt[:-1]) == backend.capacity
        backend.after_read = lambda: None
        fresh = session.read(
            SectorAddress(10), SectorCount(1), CancellationToken(), bypass_cache=True
        )
        assert fresh.fresh and fresh.acquisition_id == 1
        assert fresh.pcm == backend.raw[10 * 2352 : 11 * 2352]

    retry = tuple(backend.log[len(first_attempt) :])
    if failure == "read":
        # A command that failed returned no audio. The flush before it still
        # stands, so the session has returned nothing the cache could hold.
        assert retry == ((10, 1),)
    else:
        # The drive did transfer the target, so the retry is cleared again.
        assert retry == first_attempt


def test_media_change_invalidates_session_even_after_snapshot_restored() -> None:
    backend = CachedBackend(capacity=12)
    token = CancellationToken()
    drive = (
        HardwareService(backend)
        .load(backend.info.identifier, token)
        .with_cache_rule(backend.cache_rule())
    )
    original = backend.snapshot

    def change_target_media() -> None:
        if backend.log[-1] == (10, 1):
            backend.snapshot = replace(original, generation="replacement")

    backend.after_read = change_target_media
    with drive.open(drive.layout.media_id) as session:
        with pytest.raises(DeviceError) as first:
            session.read(SectorAddress(10), SectorCount(1), token, bypass_cache=True)
        assert first.value.code == DeviceErrorCode.MEDIA_CHANGED
        backend.snapshot = original
        backend.after_read = lambda: None
        with pytest.raises(DeviceError) as second:
            session.read(SectorAddress(10), SectorCount(1), token, bypass_cache=True)
        assert second.value.code == DeviceErrorCode.MEDIA_CHANGED
    assert backend.log[-1] == (10, 1)
    assert sum(count for _, count in backend.log[:-1]) == backend.capacity


@pytest.mark.parametrize(("native_limit", "rule_limit"), [(2, 5), (5, 2)])
def test_native_and_configured_command_limits_both_apply(
    native_limit: int, rule_limit: int
) -> None:
    backend = CachedBackend(capacity=12)
    backend.info = replace(backend.info, max_read_sectors=SectorCount(native_limit))
    token = CancellationToken()
    drive = (
        HardwareService(backend)
        .load(backend.info.identifier, token)
        .with_cache_rule(
            CacheRule(
                CacheMethod.DISPLACE,
                SectorCount(12),
                max_read_sectors=SectorCount(rule_limit),
            ),
        )
    )
    maximum = min(native_limit, rule_limit)
    assert drive.info.max_read_sectors == maximum
    with drive.open(drive.layout.media_id) as session:
        block = session.read(
            SectorAddress(10), SectorCount(maximum), token, bypass_cache=True
        )
        assert block.fresh
        with pytest.raises(DeviceError) as caught:
            session.read(
                SectorAddress(10), SectorCount(maximum + 1), token, bypass_cache=True
            )
        assert caught.value.code == DeviceErrorCode.OUT_OF_RANGE
    assert all(count <= maximum for _, count in backend.log)


class BidirectionalCache(CachedBackend):
    def connect(self, identifier: str, cancel: CancellationToken) -> FakeConnection:
        cancel.check()
        assert identifier == self.info.identifier
        connection = BidirectionalConnection(self)
        self.connections.append(connection)
        return connection


class BidirectionalConnection(CachedConnection):
    def read_audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
    ) -> AudioTransfer:
        # Independent fixture variation: successful commands also prefetch
        # backwards, to test the two-sided margin rather than only forward LRU.
        transfer = super().read_audio(
            start, count, cancel, bypass_cache=bypass_cache, c2=c2
        )
        for position in range(max(0, start - self.source.read_ahead), start):
            self.source.sector(position)
        return transfer


@pytest.mark.parametrize("target", [0, 10, 35, 69])
def test_bidirectional_prefetch_cannot_reintroduce_target_during_displacement(
    target: int,
) -> None:
    backend = BidirectionalCache(capacity=7, read_ahead=2)
    token = CancellationToken()
    drive = (
        HardwareService(backend)
        .load(backend.info.identifier, token)
        .with_cache_rule(backend.cache_rule())
    )
    with drive.open(drive.layout.media_id) as session:
        session.read(SectorAddress(target), SectorCount(3), token)
        before = backend.physical_reads.copy()
        block = session.read(
            SectorAddress(target), SectorCount(3), token, bypass_cache=True
        )
        assert block.fresh and block.acquisition_id == 1
        assert block.pcm == backend.raw[target * 2352 : (target + 3) * 2352]
    assert all(backend.physical_reads[i] > before[i] for i in range(target, target + 3))
