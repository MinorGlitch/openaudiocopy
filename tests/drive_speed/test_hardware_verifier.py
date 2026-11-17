"""Independent probes of speed commands, session guards and simulated caches."""

import ctypes
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode, SpeedSession
from openaudiocopy.core.extraction.drive_control import DriveControl
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.drive_speed import (
    CD_RATE_KBPS,
    ControlStatus,
    SpeedReason,
    SpeedSettings,
)
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.demo.backend import DemoBackend
from openaudiocopy.demo.catalog import Scenario, album_by_key
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.linux.native import SG_IO, SgRequest

from .helpers import SpeedBackend
from .test_native import LinuxSpeedHarness, WindowsSpeedHarness
from .test_pipeline import job


class UnsupportedQuery(LinuxSpeedHarness):
    def ioctl(self, fd: int, code: int, argument: int | bytearray) -> int:
        if code == SG_IO:
            assert isinstance(argument, bytearray)
            request = SgRequest.from_buffer(argument)
            cdb = ctypes.string_at(request.command, request.command_length)
            if cdb[0] == 0x5A:
                sense = bytes.fromhex("72 05 20 00")
                ctypes.memmove(request.sense, sense, len(sense))
                request.sense_length = len(sense)
                request.status = 2
                return 0
        return super().ioctl(fd, code, argument)


def test_native_query_failure_does_not_invent_confirmation_or_freshness() -> None:
    fixture = UnsupportedQuery()
    token = CancellationToken()
    drive = HardwareService(fixture.backend).load(fixture.devices[0].identifier, token)
    warnings: list[str] = []
    with drive.open(drive.layout.media_id, cancel=token) as session:
        control = DriveControl(
            session, SpeedSettings(requested_kbps=1408), warnings.append
        )
        control.prepare(token)
        block = session.read(SectorAddress(0), SectorCount(1), token)
        control.restore()

    assert fixture.speed_requests == [1408, 1408]
    assert block.pcm == fixture.raw[:2352]
    assert not block.fresh and block.acquisition_id is None
    assert control.report.initial is None
    assert control.report.changes[0].status == ControlStatus.UNCONFIRMED
    assert any("could not be determined" in warning for warning in warnings)
    assert not any("could not be restored" in warning for warning in warnings)


class CancelledQuery(LinuxSpeedHarness):
    def __init__(self, token: CancellationToken) -> None:
        super().__init__()
        self.token = token
        self.queries = 0

    def ioctl(self, fd: int, code: int, argument: int | bytearray) -> int:
        result = super().ioctl(fd, code, argument)
        if code == SG_IO:
            assert isinstance(argument, bytearray)
            request = SgRequest.from_buffer(argument)
            cdb = ctypes.string_at(request.command, request.command_length)
            if cdb[0] == 0x5A:
                self.queries += 1
                self.token.cancel()
        return result


def test_cancelled_header_does_not_issue_body_query_or_setter() -> None:
    token = CancellationToken()
    fixture = CancelledQuery(token)
    drive = HardwareService(fixture.backend).load(fixture.devices[0].identifier, token)
    with drive.open(drive.layout.media_id, cancel=token) as session:
        control = DriveControl(
            session, SpeedSettings(requested_kbps=1408), lambda _: None
        )
        with pytest.raises(JobCancelled):
            control.prepare(token)
        control.restore()
    assert fixture.queries == 1
    assert fixture.speed_requests == []


class ChangedAfterSet(WindowsSpeedHarness):
    def control(
        self,
        handle: int,
        command: int,
        payload: bytes,
        capacity: int,
        *,
        alignment: int = 1,
    ) -> bytes:
        response = super().control(
            handle, command, payload, capacity, alignment=alignment
        )
        if command == 0x24060:
            self.change_media()
        return response


def test_windows_media_change_during_set_prevents_restoration_to_replacement() -> None:
    token = CancellationToken()
    fixture = ChangedAfterSet()
    drive = HardwareService(fixture.backend).load(fixture.devices[0].identifier, token)
    warnings: list[str] = []
    with drive.open(drive.layout.media_id, cancel=token) as session:
        control = DriveControl(
            session, SpeedSettings(requested_kbps=1408), warnings.append
        )
        with pytest.raises(DeviceError) as caught:
            control.prepare(token)
        assert caught.value.code == DeviceErrorCode.MEDIA_CHANGED
        control.restore()
    assert fixture.speed_requests == [1408]
    assert any("could not be restored" in warning for warning in warnings)


@pytest.mark.parametrize("factory", [LinuxSpeedHarness, WindowsSpeedHarness])
def test_speed_commands_require_the_session_owner(
    factory: type[LinuxSpeedHarness] | type[WindowsSpeedHarness],
) -> None:
    fixture = factory()
    token = CancellationToken()
    drive = HardwareService(fixture.backend).load(fixture.devices[0].identifier, token)
    with drive.open(drive.layout.media_id, cancel=token) as session:
        assert isinstance(session, SpeedSession)
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(session.set_read_speed, 1408, token)
            with pytest.raises(DeviceError) as caught:
                future.result()
        assert caught.value.code == DeviceErrorCode.BUSY
        assert session.read_speed(token).current_kbps == 4224
    assert fixture.speed_requests == []


def test_demo_speed_change_does_not_displace_cached_audio() -> None:
    backend = DemoBackend(album_by_key("quick"), Scenario.CACHED, fast=True)
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    drive = drive.with_declared_features(backend.read_features)
    with drive.open(drive.layout.media_id, cancel=token) as session:
        assert isinstance(session, SpeedSession)
        first = session.read(SectorAddress(310), SectorCount(1), token)
        assert first.fresh and first.acquisition_id is not None
        before = dict(backend.cache)
        session.set_read_speed(1408, token)
        assert dict(backend.cache) == before
        cached = session.read(SectorAddress(310), SectorCount(1), token)
        assert not cached.fresh and cached.acquisition_id is None
        assert cached.pcm == first.pcm
        physical = session.read(
            SectorAddress(310), SectorCount(1), token, bypass_cache=True
        )
        assert physical.fresh and physical.acquisition_id != first.acquisition_id


def test_ignored_recovery_request_stops_commands_without_claiming_success(
    tmp_path: Path,
) -> None:
    backend = SpeedBackend()
    backend.ignore = True
    backend.sensitive = True
    result = job(backend, tmp_path, SpeedSettings(reduce_speed=True)).run()

    assert result.phase == JobPhase.FAILED
    changes = result.drive_control.changes
    reductions = [c for c in changes if c.reason == SpeedReason.RECOVERY]
    assert reductions == []
    assert result.drive_control.available_rates == (4224,)
    assert changes[-1].reason == SpeedReason.RESTORE
    assert not result.drive_control.evaluations


def test_actual_rounded_rates_drive_recovery_and_restoration(tmp_path: Path) -> None:
    backend = SpeedBackend()
    backend.sensitive = True

    def quantize() -> None:
        backend.rate = max(
            rate for rate in (176, 704, 1408, 2816, 4224) if rate <= backend.rate
        )

    backend.after_speed = quantize
    result = job(backend, tmp_path, SpeedSettings(reduce_speed=True)).run()

    assert result.phase == JobPhase.COMPLETED, result.failure
    reductions = [
        c for c in result.drive_control.changes if c.reason == SpeedReason.RECOVERY
    ]
    assert result.drive_control.available_rates == (176, 704, 1408, 2816, 4224)
    assert reductions
    previous = 4224
    for change in reductions:
        assert change.requested_kbps == change.reported_kbps
        assert change.reported_kbps in result.drive_control.available_rates
        assert change.reported_kbps is not None and change.reported_kbps < previous
        previous = change.reported_kbps
    assert previous <= 8 * CD_RATE_KBPS
    restored = result.drive_control.changes[-1]
    assert restored.reason == SpeedReason.RESTORE
    assert restored.requested_kbps is None
    assert restored.command_accepted
    assert backend.rate == 4224
    with wave.open(str(result.tracks[0].output), "rb") as stream:
        assert stream.readframes(stream.getnframes()) == backend.raw[: 4 * 2352]
