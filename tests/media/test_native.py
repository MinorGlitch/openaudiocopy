"""Tray commands pass through native ABI boundaries without issuing real I/O."""

import ctypes
from dataclasses import replace
from pathlib import Path
from threading import Thread
from unittest.mock import Mock

import pytest
from support.media import TrayBackend, TrayConnection
from support.native_harness import LinuxHarness, WindowsHarness

from openaudiocopy.application.media import MediaUpdate, check_disc
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import (
    DeviceError,
    DeviceErrorCode,
    EjectSession,
    TrayLockSession,
)
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.drive_speed import SpeedSettings
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.devices.hardware.linux.native import NativeCd as LinuxCd
from openaudiocopy.devices.hardware.macos.backend import MacOSBackend
from openaudiocopy.devices.hardware.macos.registry import RegistryDrive
from openaudiocopy.devices.hardware.macos.tray import TrayApi
from openaudiocopy.devices.hardware.service import HardwareService
from openaudiocopy.devices.hardware.windows.native import NativeCd as WindowsCd


@pytest.mark.parametrize("platform", [LinuxHarness, WindowsHarness])
def test_native_lock_unlock_eject_and_close(
    platform: type[LinuxHarness | WindowsHarness],
) -> None:
    fixture = platform()
    hardware = HardwareService(fixture.backend)
    token = CancellationToken()
    drive = hardware.load(fixture.devices[0].identifier, token)
    with drive.open(drive.layout.media_id) as session:
        assert isinstance(session, TrayLockSession)
        session.set_tray_locked(True, token)
        session.set_tray_locked(True, token)
        session.set_tray_locked(False, token)
    drive.eject(token)
    hardware.close_tray(drive.info.identifier, token)
    if isinstance(fixture, LinuxHarness):
        assert fixture.tray_commands == [
            (0x5329, 1),
            (0x5329, 0),
            (0x5309, 0),
            (0x5319, 0),
        ]
    else:
        assert fixture.tray_commands == [
            (0x2D0940, b"\1"),
            (0x2D0940, b"\0"),
            (0x2D4808, b""),
            (0x2D480C, b""),
        ]
    assert len(fixture.closed) == len(fixture.opened)


@pytest.mark.parametrize("platform", [LinuxHarness, WindowsHarness])
def test_closing_native_handle_releases_owned_lock(
    platform: type[LinuxHarness | WindowsHarness],
) -> None:
    fixture = platform()
    token = CancellationToken()
    drive = HardwareService(fixture.backend).load(fixture.devices[0].identifier, token)
    with drive.open(drive.layout.media_id) as session:
        assert isinstance(session, TrayLockSession)
        session.set_tray_locked(True, token)
        token.cancel()
    assert len(fixture.tray_commands) == 2
    assert fixture.tray_commands[-1][1] in (0, b"\0")
    assert len(fixture.closed) == len(fixture.opened)


@pytest.mark.parametrize("platform", [LinuxHarness, WindowsHarness])
def test_stale_generation_cannot_eject(
    platform: type[LinuxHarness | WindowsHarness],
) -> None:
    fixture = platform()
    token = CancellationToken()
    drive = HardwareService(fixture.backend).load(fixture.devices[0].identifier, token)
    fixture.change_media()
    with pytest.raises(DeviceError) as error:
        drive.eject(token)
    assert error.value.code == DeviceErrorCode.MEDIA_CHANGED
    assert not fixture.tray_commands


@pytest.mark.parametrize("platform", [LinuxHarness, WindowsHarness])
@pytest.mark.parametrize("generation_fails", [False, True])
def test_eject_checks_insertion_without_reading_toc(
    platform: type[LinuxHarness | WindowsHarness],
    generation_fails: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = platform()
    token = CancellationToken()
    drive = HardwareService(fixture.backend).load(fixture.devices[0].identifier, token)
    reader = LinuxCd if isinstance(fixture, LinuxHarness) else WindowsCd
    toc_reads: list[bool] = []

    def unreadable_toc(self: object, cancel: CancellationToken) -> bytes:
        toc_reads.append(True)
        raise DeviceError(DeviceErrorCode.READ_FAILED, "TOC unreadable")

    def failed_generation(self: object, cancel: CancellationToken) -> str:
        raise DeviceError(DeviceErrorCode.READ_FAILED, "Cannot confirm insertion")

    monkeypatch.setattr(reader, "toc", unreadable_toc)
    if generation_fails:
        monkeypatch.setattr(reader, "generation", failed_generation)
        with pytest.raises(DeviceError) as error:
            drive.eject(token)
        assert error.value.code == DeviceErrorCode.READ_FAILED
        assert not fixture.tray_commands
    else:
        drive.eject(token)
        assert len(fixture.tray_commands) == 1

    assert not toc_reads
    assert len(fixture.closed) == len(fixture.opened)


def test_cancel_after_native_lock_still_unlocks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = WindowsHarness()
    token = CancellationToken()
    control = fixture.control

    def cancel_on_lock(
        handle: int, command: int, payload: bytes, capacity: int, *, alignment: int = 1
    ) -> bytes:
        result = control(handle, command, payload, capacity, alignment=alignment)
        if command == 0x2D0940 and payload == b"\1":
            token.cancel()
        return result

    monkeypatch.setattr(fixture, "control", cancel_on_lock)
    drive = HardwareService(fixture.backend).load(fixture.devices[0].identifier, token)
    with pytest.raises(JobCancelled), drive.open(drive.layout.media_id) as session:
        assert isinstance(session, TrayLockSession)
        session.set_tray_locked(True, token)
    assert fixture.tray_commands == [(0x2D0940, b"\1"), (0x2D0940, b"\0")]


def test_macos_eject_and_empty_tray_use_bound_registry_device() -> None:
    registry = [RegistryDrive("macos:7", "Optical drive", "disk2", "100")]
    calls: list[tuple[RegistryDrive, bool]] = []
    backend = MacOSBackend(
        registry=lambda cancel: tuple(registry),
        tray_control=lambda drive, opened, cancel: calls.append((drive, opened)),
    )
    token = CancellationToken()
    backend.set_tray("macos:7", token, opened=True, generation="100")
    registry[0] = replace(registry[0], bsd_name=None, generation=None)
    backend.set_tray("macos:7", token, opened=False, generation=None)
    assert [opened for _, opened in calls] == [True, False]
    with pytest.raises(DeviceError) as error:
        backend.set_tray("macos:7", token, opened=True, generation="100")
    assert error.value.code == DeviceErrorCode.MEDIA_CHANGED
    assert len(calls) == 2
    registry.clear()
    with pytest.raises(DeviceError) as error:
        backend.set_tray("macos:7", token, opened=False, generation=None)
    assert error.value.code == DeviceErrorCode.DISCONNECTED


def test_linux_failed_lock_command_still_clears_kernel_lock_flag() -> None:
    commands: list[int] = []
    closed: list[int] = []

    def ioctl(_fd: int, code: int, payload: int | bytearray) -> int:
        assert code == 0x5329 and isinstance(payload, int)
        commands.append(payload)
        if payload:
            raise OSError(5, "Hardware lock command failed")
        return 0

    reader = LinuxCd(42, ioctl, closed.append, max_transfer_bytes=2352)
    with pytest.raises(DeviceError):
        reader.set_tray_locked(True, CancellationToken())
    reader.close()
    assert commands == [1, 0] and closed == [42]


@pytest.mark.parametrize("failure", ["none", "command", "media"])
def test_macos_native_tray_rechecks_media_and_releases_references(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    io, cf, dr = Mock(), Mock(), Mock()
    io.IORegistryEntryIDMatching.return_value = 111
    io.IOServiceGetMatchingService.return_value = 222

    def path(_service: int, _plane: bytes, result: ctypes.Array[ctypes.c_char]) -> int:
        result.value = b"IOService:/fixture"
        return 0

    io.IORegistryEntryGetPath.side_effect = path
    cf.CFStringCreateWithCString.return_value = 333
    dr.DRDeviceCopyDeviceForIORegistryEntryPath.return_value = 444
    dr.DRDeviceEjectMedia.return_value = 1 if failure == "command" else 0
    monkeypatch.setattr(
        "openaudiocopy.devices.hardware.macos.tray.sys.platform", "darwin"
    )
    monkeypatch.setattr(ctypes, "CDLL", Mock(side_effect=[io, cf, dr]))
    checked: list[bool] = []

    def check() -> None:
        checked.append(True)
        if failure == "media":
            raise DeviceError(DeviceErrorCode.MEDIA_CHANGED, "CD replaced")

    api = TrayApi()
    if failure == "none":
        api.move(7, True, CancellationToken(), check)
    else:
        with pytest.raises(DeviceError):
            api.move(7, True, CancellationToken(), check)
    assert checked == [True]
    assert dr.DRDeviceEjectMedia.call_count == (failure != "media")
    assert [call.args for call in cf.CFRelease.call_args_list] == [(333,), (444,)]
    io.IOObjectRelease.assert_called_once_with(222)


def test_linux_cancel_immediately_after_lock_releases_native_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = LinuxHarness()
    token = CancellationToken()
    invoke = fixture.ioctl

    def cancel_after_lock(fd: int, command: int, argument: int | bytearray) -> int:
        result = invoke(fd, command, argument)
        if command == 0x5329 and argument == 1:
            token.cancel()
        return result

    monkeypatch.setattr(fixture, "ioctl", cancel_after_lock)
    drive = HardwareService(fixture.backend).load(fixture.devices[0].identifier, token)

    with pytest.raises(JobCancelled), drive.open(drive.layout.media_id) as session:
        assert isinstance(session, TrayLockSession)
        session.set_tray_locked(True, token)

    assert fixture.tray_commands == [(0x5329, 1), (0x5329, 0)]
    assert len(fixture.opened) == len(fixture.closed)


@pytest.mark.parametrize("platform", [LinuxHarness, WindowsHarness])
def test_session_eject_closes_read_handle_before_native_tray_command(
    platform: type[LinuxHarness | WindowsHarness],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = platform()
    token = CancellationToken()
    drive = HardwareService(fixture.backend).load(fixture.devices[0].identifier, token)
    native_type = LinuxCd if isinstance(fixture, LinuxHarness) else WindowsCd
    linux_move = LinuxCd.set_tray
    windows_move = WindowsCd.set_tray
    commands = []

    def check_read_handle_closed(
        native: LinuxCd | WindowsCd, opened: bool, cancel: CancellationToken
    ) -> None:
        # Only the short-lived tray-control handle may remain open now.
        assert len(fixture.closed) == len(fixture.opened) - 1
        commands.append(opened)
        if isinstance(native, LinuxCd):
            linux_move(native, opened, cancel)
        else:
            windows_move(native, opened, cancel)

    monkeypatch.setattr(native_type, "set_tray", check_read_handle_closed)
    with drive.open(drive.layout.media_id) as session:
        assert isinstance(session, EjectSession)
        session.eject(token)
        with pytest.raises(DeviceError) as error:
            session.read(SectorAddress(0), SectorCount(1), token)
        assert error.value.code == DeviceErrorCode.CLOSED

    assert commands == [True]
    assert len(fixture.opened) == len(fixture.closed)


def test_background_refresh_does_not_discard_requested_automatic_eject(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = TrayBackend()
    hardware = HardwareService(backend)
    token = CancellationToken()
    drive = hardware.load(backend.info.identifier, token)
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(
            lock_tray=True,
            eject_when_read=True,
            use_accuraterip=False,
            speed=SpeedSettings(requested_kbps=1400),
        ),
    )
    close = TrayConnection.close
    refresh_results: list[MediaUpdate] = []

    def close_while_refresh_runs(connection: TrayConnection) -> None:
        close(connection)
        # Race the monitor against the boundary where the native read handle
        # closes, while automatic eject still needs ownership of the drive.
        refresh = Thread(
            target=lambda: refresh_results.append(
                check_disc(hardware, drive.info.identifier, drive, token)
            ),
            name="media-poll",
        )
        refresh.start()
        refresh.join(5)
        assert not refresh.is_alive()
        assert refresh_results[-1].error == DeviceErrorCode.BUSY

    def reject_separate_eject(
        selected: HardwareDrive, cancel: CancellationToken
    ) -> None:
        raise AssertionError("Automatic eject must retain the reading session's lock")

    monkeypatch.setattr(TrayConnection, "close", close_while_refresh_runs)
    monkeypatch.setattr(HardwareDrive, "eject", reject_separate_eject)
    result = ExtractionJob(plan, drive, token).run()

    assert result.phase == JobPhase.COMPLETED, result.failure
    assert len(refresh_results) == 1
    assert "eject" in backend.commands, result.warnings
    assert not backend.locked
    assert all(connection.closed for connection in backend.connections)
