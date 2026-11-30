"""Unreadable cache-clearing audio must not permanently block a healthy target."""

from pathlib import Path
from time import monotonic

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import (
    CachePreparationError,
    DeviceError,
    DeviceErrorCode,
)
from openaudiocopy.core.models.units import (
    SampleFrameCount,
    SampleFramePosition,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.demo.audio import AlbumPcm
from openaudiocopy.demo.catalog import Scenario, album_by_key
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.acquisition import displace
from openaudiocopy.devices.hardware.cache import CachePlanner, CacheRetry, SectorRead
from openaudiocopy.devices.hardware.capabilities import CacheMethod, CacheRule
from openaudiocopy.devices.hardware.interfaces import AudioTransfer
from openaudiocopy.devices.hardware.read_history import ReadHistory
from openaudiocopy.devices.hardware.scsi_sense import command_error
from openaudiocopy.devices.hardware.session import HardwareSession

from .cache_fakes import CachedBackend, CachedConnection


class DamagedCacheConnection(CachedConnection):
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
        if start <= 8 < start + count:
            self.source.log.append((start, count))
            raise DeviceError(DeviceErrorCode.READ_FAILED, "Unreadable sector")
        return super().read_audio(
            start, count, cancel, bypass_cache=bypass_cache, c2=c2
        )


class DamagedCacheBackend(CachedBackend):
    def connect(
        self, identifier: str, cancel: CancellationToken
    ) -> DamagedCacheConnection:
        cancel.check()
        assert identifier == self.info.identifier
        connection = DamagedCacheConnection(self)
        self.connections.append(connection)
        return connection


def test_acquisition_leaves_a_bad_window_and_still_evicts_corrupt_target() -> None:
    backend = DamagedCacheBackend(capacity=3)
    backend.corrupt_first.add(10)
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    drive = drive.with_cache_rule(backend.cache_rule())

    with drive.open(drive.layout.media_id) as session:
        assert isinstance(session, HardwareSession)
        initial = session.read(SectorAddress(10), SectorCount(1), token)
        expected = backend.raw[10 * 2352 : 11 * 2352]
        assert initial.pcm != expected and not initial.fresh

        # The three sectors before the target hold unreadable sector 8. The
        # same acquisition then reads the three sectors after the target.
        first = session.read(
            SectorAddress(10), SectorCount(1), token, bypass_cache=True
        )
        failed_start, failed_count = backend.log[1]
        assert (failed_start, failed_count) == (7, 3)
        assert backend.log[2:-1] == [(11, 3)]
        assert session._cache_planner.failures == (
            SectorRead(SectorAddress(failed_start), SectorCount(failed_count)),
        )
        assert first.pcm == expected
        assert first.fresh and first.acquisition_id == 1
        assert backend.physical_reads[10] == 2

        # The next acquisition does not try the bad window again.
        failed_at = len(backend.log)
        second = session.read(
            SectorAddress(10), SectorCount(1), token, bypass_cache=True
        )
        assert backend.log[failed_at:-1] == [(11, 3)]
        assert second.fresh and second.acquisition_id == 2
        assert backend.physical_reads[10] == 3


def test_virtual_unreadable_displacement_does_not_block_neighboring_audio(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAUDIOCOPY_VIRTUAL_FAST", "1")
    workspace = open_workspace(
        tmp_path / "workspace", album_by_key("quick"), Scenario.UNREADABLE
    )
    rule = CacheRule(CacheMethod.DISPLACE, SectorCount(32))
    drive = workspace.drive.with_cache_rule(rule)
    token = CancellationToken()
    # The first displacement contains sector 390, the scenario's damaged sector.
    # The requested audio begins after it, and the acquisition clears the cache
    # with the 32 sectors after the target.
    with drive.open(drive.layout.media_id) as session:
        assert isinstance(session, HardwareSession)
        result = session.read(
            SectorAddress(400), SectorCount(8), token, bypass_cache=True
        )
        expected = AlbumPcm(workspace.album.layout).read(
            SampleFramePosition(400 * 588), SampleFrameCount(8 * 588)
        )
        assert result.fresh and result.acquisition_id == 1
        assert result.pcm == expected
        assert session._cache_planner.failures == (
            SectorRead(SectorAddress(368), SectorCount(32)),
        )
        assert session._cache_planner.readable_ranges == (
            SectorRead(SectorAddress(408), SectorCount(32)),
        )


@pytest.mark.parametrize(
    ("failure", "deferred"),
    [
        (DeviceError(DeviceErrorCode.TIMEOUT, "Displacement timed out"), False),
        (command_error(bytes.fromhex("7000030000000006000000001105")), False),
        (command_error(bytes.fromhex("7203110000000000")), False),
        (command_error(bytes.fromhex("710003000000000a00000000110500000000")), True),
        (command_error(bytes.fromhex("7303110600000000")), True),
    ],
)
def test_cold_cache_relocates_after_both_local_windows_fail(
    monkeypatch: pytest.MonkeyPatch,
    failure: DeviceError,
    deferred: bool,
) -> None:
    backend = CachedBackend(capacity=4, read_ahead=2)
    backend.corrupt_first.add(20)
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    drive = drive.with_cache_rule(backend.cache_rule())
    read_audio = CachedConnection.read_audio

    def damaged(
        connection: CachedConnection,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
    ) -> AudioTransfer:
        if start != 20 and start >= 11 and start + count <= 32:
            raise failure
        return read_audio(
            connection, start, count, cancel, bypass_cache=bypass_cache, c2=c2
        )

    monkeypatch.setattr(CachedConnection, "read_audio", damaged)
    expected = backend.raw[20 * 2352 : 21 * 2352]
    with drive.open(drive.layout.media_id) as session:
        assert isinstance(session, HardwareSession)
        start, count = SectorAddress(20), SectorCount(1)
        assert session.read(start, count, token).pcm != expected

        # A timeout or a current medium error at each local window sends the
        # third attempt of the same acquisition to a distant one. A deferred
        # error may belong to an earlier command, so both local windows are
        # tried again in half packets first; that takes a second acquisition.
        local = [(14, 4), (23, 4)]
        if deferred:
            local += [(14, 2), (23, 2)]
            with pytest.raises(CachePreparationError) as error:
                session.read(start, count, token, bypass_cache=True)
            assert error.value.code == failure.code
            assert (error.value.start, error.value.count) == (14, 2)
            assert backend.physical_reads[start] == 1

        result = session.read(start, count, token, bypass_cache=True)
        remembered = session._cache_planner.failures

    assert result.fresh and result.acquisition_id == 1 and result.pcm == expected
    assert backend.physical_reads[start] == 2
    assert [(read.start, read.count) for read in remembered] == local

    # The failed commands never reached the simulated cache or its log.
    eviction = backend.log[1:-1]
    size = 1 if deferred else 2
    first = eviction[0][0]
    assert eviction == [(first + i, size) for i in range(0, 4, size)]
    assert first + 4 <= 11 or first >= 32


def test_post_transfer_media_failures_do_not_trigger_distant_window() -> None:
    backend = CachedBackend(capacity=8, read_ahead=2)
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    rule = backend.cache_rule()
    planner = CachePlanner()
    target = SectorRead(SectorAddress(20), SectorCount(1))
    connection = CachedConnection(backend)

    def media_failure(cancel: CancellationToken) -> None:
        cancel.check()
        raise command_error(bytes.fromhex("710003000000000a00000000110500000000"))

    # Each call tries three windows, alternating between the two local ones.
    for _ in range(2):
        with pytest.raises(CachePreparationError):
            displace(
                connection,
                drive.layout,
                rule,
                target,
                token,
                media_failure,
                cache_planner=planner,
                history=ReadHistory(rule),
                clock=monotonic,
            )

    plan = planner.plan(drive.layout, target, rule, backend.info.max_read_sectors)
    assert backend.log == [(10, 8), (23, 8), (10, 4), (23, 4), (10, 2), (23, 2)]
    assert plan.window is not None and plan.window.start in (10, 23)
    assert plan.reads[0].count == 1
    assert planner.readable_ranges == ()


def test_deferred_reads_crossing_new_target_do_not_exhaust_both_windows() -> None:
    backend = CachedBackend(capacity=8)
    drive = HardwareService(backend).load(backend.info.identifier, CancellationToken())
    planner = CachePlanner()
    for start, size in [(18, 8), (9, 8), (18, 4)]:
        planner.failed(
            SectorRead(SectorAddress(start), SectorCount(size)),
            retry=CacheRetry.DEFERRED_MEDIUM_ERROR,
        )

    plan = planner.plan(
        drive.layout,
        SectorRead(SectorAddress(20), SectorCount(1)),
        backend.cache_rule(),
        backend.info.max_read_sectors,
    )
    assert plan.window is not None and plan.window.start in (12, 21)
