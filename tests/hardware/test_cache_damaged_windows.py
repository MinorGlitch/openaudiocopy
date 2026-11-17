"""Unreadable cache-clearing audio must not permanently block a healthy target."""

from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import (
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
from openaudiocopy.devices.hardware.capabilities import CacheMethod, CacheRule
from openaudiocopy.devices.hardware.interfaces import AudioTransfer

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
