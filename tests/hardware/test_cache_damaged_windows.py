"""Unreadable cache-clearing audio must not permanently block a healthy target."""

from pathlib import Path
from time import monotonic

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import (
    CachePreparationError,
    DeviceError,
    DeviceErrorCode,
    GroupReadSession,
    ReadBlock,
    ReadRequest,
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
from openaudiocopy.devices.hardware.scsi_sense import command_error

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
        if start <= 12 < start + count:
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


@pytest.mark.parametrize("grouped", [False, True])
def test_retry_avoids_bad_displacement_but_still_evicts_corrupt_target(
    grouped: bool,
) -> None:
    backend = DamagedCacheBackend(capacity=3)
    backend.corrupt_first.add(10)
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    drive = drive.with_cache_rule(backend.cache_rule())
    received: list[ReadBlock] = []
    commands: list[int] = []

    with drive.open(drive.layout.media_id) as session:
        initial = session.read(SectorAddress(10), SectorCount(1), token)
        expected = backend.raw[10 * 2352 : 11 * 2352]
        assert initial.pcm != expected and not initial.fresh

        def read() -> None:
            if grouped:
                assert isinstance(session, GroupReadSession)
                session.read_group(
                    (
                        ReadRequest(SectorAddress(10), SectorCount(1)),
                        ReadRequest(SectorAddress(11), SectorCount(1)),
                    ),
                    token,
                    before_read=commands.append,
                    received=lambda _, block: received.append(block),
                    bypass_cache=True,
                )
            else:
                received.append(
                    session.read(
                        SectorAddress(10), SectorCount(1), token, bypass_cache=True
                    )
                )

        with pytest.raises(DeviceError) as failure:
            read()
        assert failure.value.code == DeviceErrorCode.READ_FAILED
        assert received == []
        assert backend.physical_reads[10] == 1
        failed_start, failed_count = backend.log[-1]
        assert failed_start <= 12 < failed_start + failed_count
        assert all(start != 10 for start, _ in backend.log[1:])
        failed_at = len(backend.log)

        read()
        assert received[0].pcm == expected
        assert all(block.fresh and block.acquisition_id == 1 for block in received)
        assert backend.physical_reads[10] == 2
        assert all(
            not start <= 12 < start + count for start, count in backend.log[failed_at:]
        )
        if grouped:
            assert commands == [0, 0, 1]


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
    # The requested audio ends before it; a different clearing window is usable.
    with drive.open(drive.layout.media_id) as session:
        with pytest.raises(DeviceError) as failure:
            session.read(SectorAddress(380), SectorCount(8), token, bypass_cache=True)
        assert failure.value.code == DeviceErrorCode.READ_FAILED

        result = session.read(
            SectorAddress(380), SectorCount(8), token, bypass_cache=True
        )
        expected = AlbumPcm(workspace.album.layout).read(
            SampleFramePosition(380 * 588), SampleFrameCount(8 * 588)
        )
        assert result.fresh and result.acquisition_id == 1
        assert result.pcm == expected


@pytest.mark.parametrize(
    ("failure", "attempts"),
    [
        (DeviceError(DeviceErrorCode.TIMEOUT, "Displacement timed out"), 2),
        (command_error(bytes.fromhex("7000030000000006000000001105")), 2),
        (command_error(bytes.fromhex("7203110000000000")), 2),
        (command_error(bytes.fromhex("710003000000000a00000000110500000000")), 4),
        (command_error(bytes.fromhex("7303110600000000")), 4),
    ],
)
def test_cold_cache_relocates_after_both_local_windows_fail(
    monkeypatch: pytest.MonkeyPatch,
    failure: DeviceError,
    attempts: int,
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
        start, count = SectorAddress(20), SectorCount(1)
        assert session.read(start, count, token).pcm != expected
        failed = []
        for _ in range(attempts):
            with pytest.raises(CachePreparationError) as error:
                session.read(start, count, token, bypass_cache=True)
            assert error.value.code == failure.code
            failed.append(error.value.start)
        assert min(failed) < start < max(failed)
        assert backend.physical_reads[start] == 1

        result = session.read(start, count, token, bypass_cache=True)

    assert result.fresh and result.acquisition_id == 1 and result.pcm == expected
    assert backend.physical_reads[start] == 2
    eviction = backend.log[1:-1]
    assert len(eviction) == attempts
    first = eviction[0][0]
    size = 4 // attempts
    assert eviction == [(first + i * size, size) for i in range(attempts)]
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

    for _ in range(4):
        with pytest.raises(CachePreparationError):
            displace(
                connection,
                drive.layout,
                rule,
                target,
                token,
                media_failure,
                cache_planner=planner,
                clock=monotonic,
            )

    plan = planner.plan(drive.layout, target, rule, backend.info.max_read_sectors)
    assert [size for _, size in backend.log] == [8, 8, 4, 4]
    assert plan.window is not None and plan.window.start in (10, 23)
    assert plan.reads[0].count == 2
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
