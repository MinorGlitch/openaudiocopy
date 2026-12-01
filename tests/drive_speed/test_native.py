"""Documented command bytes through real platform adapters and hardware sessions."""

import ctypes
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from support.drive_speed import (
    TRACK_BYTES,
    UNREADABLE_READS,
    LinuxSpeedHarness,
    SpeedBackend,
    WindowsSpeedHarness,
    assert_query,
    capabilities,
    job,
    recovery_requests,
    sectors,
    track_audio,
)
from support.scripted_drive import full_toc

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode, SpeedSession
from openaudiocopy.core.extraction.drive_control import DriveControl
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.drive_speed import (
    CD_RATE_KBPS,
    ControlStatus,
    DriveSpeed,
    SpeedReason,
    SpeedSettings,
)
from openaudiocopy.core.models.recovery import RecoveryStatus
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.demo.backend import DemoBackend
from openaudiocopy.demo.catalog import Scenario, album_by_key
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.linux.native import SG_IO, SgRequest
from openaudiocopy.devices.hardware.macos.backend import MacOSBackend
from openaudiocopy.devices.hardware.macos.ioctl import NativeCd, TocRequest
from openaudiocopy.devices.hardware.macos.registry import RegistryDrive
from openaudiocopy.devices.hardware.mmc_speed import decode_speed, read_speed


@pytest.mark.parametrize("factory", [LinuxSpeedHarness, WindowsSpeedHarness])
def test_native_speed_commands_reach_hardware_session(
    factory: type[LinuxSpeedHarness] | type[WindowsSpeedHarness],
) -> None:
    fixture = factory()
    token = CancellationToken()
    drive = HardwareService(fixture.backend).load(fixture.devices[0].identifier, token)
    with drive.open(drive.layout.media_id, cancel=token) as session:
        assert isinstance(session, SpeedSession)
        assert session.read_speed(token) == DriveSpeed(4224, 8448)
        session.set_read_speed(1408, token)
        assert session.read_speed(token) == DriveSpeed(1408, 8448)
        session.set_read_speed(None, token)
    assert fixture.speed_requests == [1408, 65535]


def test_windows_read_handle_can_set_when_query_handle_is_denied() -> None:
    fixture = WindowsSpeedHarness()
    fixture.deny_query = True
    token = CancellationToken()
    drive = HardwareService(fixture.backend).load(fixture.devices[0].identifier, token)
    with drive.open(drive.layout.media_id, cancel=token) as session:
        assert isinstance(session, SpeedSession)
        with pytest.raises(DeviceError) as caught:
            session.read_speed(token)
        assert caught.value.code == DeviceErrorCode.PERMISSION_DENIED
        session.set_read_speed(1408, token)
    assert fixture.speed_requests == [1408]


def test_macos_speed_forwarding_uses_native_uint16(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rate = 4224
    requests: list[int] = []
    monkeypatch.setattr(
        "openaudiocopy.devices.hardware.macos.ioctl.os",
        SimpleNamespace(close=lambda _: None),
    )

    def ioctl(_fd: int, command: int, payload: bytearray) -> None:
        nonlocal rate
        if command == 0x40026463:
            assert len(payload) == 2
            payload[:] = rate.to_bytes(2, sys.byteorder)
        elif command == 0x80026463:
            assert len(payload) == 2
            rate = int.from_bytes(payload, sys.byteorder)
            requests.append(rate)
        else:
            request = TocRequest.from_buffer(payload)
            toc = full_toc()
            ctypes.memmove(request.buffer, toc, len(toc))
            request.buffer_length = len(toc)

    registry = (RegistryDrive("macos:90", "Reader", "disk7", "200", "1.0"),)
    backend = MacOSBackend(
        lambda _: registry,
        lambda _: NativeCd(42, ioctl),
        direct_opener=None,
    )
    token = CancellationToken()
    drive = HardwareService(backend).load("macos:90", token)
    with drive.open(drive.layout.media_id, cancel=token) as session:
        assert isinstance(session, SpeedSession)
        assert session.read_speed(token) == DriveSpeed(current_kbps=4224)
        session.set_read_speed(1408, token)
        assert session.read_speed(token) == DriveSpeed(current_kbps=1408)
        session.set_read_speed(None, token)
    assert requests == [1408, 65535]


@pytest.mark.parametrize("value", [0, 65535])
def test_unknown_speed_is_not_a_numeric_rate(value: int) -> None:
    assert decode_speed(capabilities(value, value)) == DriveSpeed()


@pytest.mark.parametrize(
    "damage", ["short", "length", "descriptor", "page", "duplicate"]
)
def test_malformed_capabilities_are_rejected(damage: str) -> None:
    data = bytearray(capabilities())
    if damage == "short":
        data.pop()
    elif damage == "length":
        data[0:2] = (65535).to_bytes(2, "big")
    elif damage == "descriptor":
        data[6:8] = (200).to_bytes(2, "big")
    elif damage == "page":
        data[21] = 255
    else:
        data += data[20:]
        data[0:2] = (len(data) - 2).to_bytes(2, "big")
    with pytest.raises(DeviceError) as caught:
        decode_speed(bytes(data))
    assert caught.value.code == DeviceErrorCode.INVALID_RESPONSE


@pytest.mark.parametrize("fault", ["header", "body", "limit"])
def test_query_validates_lengths_before_using_rate(fault: str) -> None:
    calls: list[int] = []

    def command(cdb: bytes, size: int, _cancel: CancellationToken) -> bytes:
        assert_query(cdb, size)
        calls.append(size)
        data = capabilities()[:size]
        if (fault == "header" and len(calls) == 1) or (
            fault == "body" and len(calls) == 2
        ):
            return data[:-1]
        return data

    with pytest.raises(DeviceError):
        read_speed(
            command, CancellationToken(), maximum_bytes=8 if fault == "limit" else 4096
        )
    assert len(calls) == (2 if fault == "body" else 1)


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


def test_ignored_probes_confirm_no_lower_rate_and_reading_still_finishes(
    tmp_path: Path,
) -> None:
    backend = SpeedBackend()
    backend.ignore = True
    backend.sensitive = True

    result = job(backend, tmp_path, SpeedSettings(reduce_speed=True)).run()

    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.drive_control.available_rates == (4224,)
    assert recovery_requests(result) == []
    assert not result.drive_control.evaluations
    assert result.drive_control.changes[-1].reason == SpeedReason.RESTORE
    for read in result.tracks[0].passes:
        assert read.recovery.status == RecoveryStatus.SUSPICIOUS
    assert track_audio(result, 2) == backend.raw[TRACK_BYTES:]


def test_ignored_recovery_request_stops_adaptation_and_reading_still_finishes(
    tmp_path: Path,
) -> None:
    backend = SpeedBackend()
    backend.sensitive = True
    # Probing confirms the lower rates. The drive ignores requests from the
    # first audio read onwards.
    backend.after_read = lambda: setattr(backend, "ignore", True)

    result = job(backend, tmp_path, SpeedSettings(reduce_speed=True)).run()

    assert result.phase == JobPhase.COMPLETED, result.failure
    assert len(result.drive_control.available_rates) > 1
    ignored, restored = result.drive_control.changes[-2:]
    assert recovery_requests(result) == [2112]
    assert ignored.reason == SpeedReason.RECOVERY
    assert ignored.reported_kbps == 4224
    assert ignored.status == ControlStatus.UNCHANGED
    assert restored.reason == SpeedReason.RESTORE
    assert not result.drive_control.evaluations

    # Both passes read the damaged block at the unchanged rate: one failed
    # ordinary read, then one command each for sectors 2 and 3. Sector 2
    # fails again and leaves the single round of Low quality after three
    # failed rereads. The clean block before them takes one command.
    for read in result.tracks[0].passes:
        assert read.recovery.status == RecoveryStatus.SUSPICIOUS
        assert read.recovery.read_commands == 1 + 1 + 2 + UNREADABLE_READS
        assert read.recovery.read_errors == 1 + 1 + UNREADABLE_READS
        assert read.recovery.suspicious_ranges == (sectors(2, 1),)
    assert track_audio(result, 2) == backend.raw[TRACK_BYTES:]


def test_actual_rounded_rates_drive_recovery_and_restoration(tmp_path: Path) -> None:
    backend = SpeedBackend()
    backend.sensitive = True

    def quantize() -> None:
        backend.rate = max(
            rate for rate in (176, 704, 1408, 2816, 4224) if rate <= backend.rate
        )

    backend.after_speed = quantize
    result = job(backend, tmp_path, SpeedSettings(reduce_speed=True)).run()

    # Among the rates the drive reports, 1408 is the highest at most half of
    # 4224, and the block reads at it.
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert recovery_requests(result) == [1408]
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
    assert track_audio(result, 1) == backend.raw[:TRACK_BYTES]
