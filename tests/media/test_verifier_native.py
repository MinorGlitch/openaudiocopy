"""Independent extraction cleanup probes using emulated optical connections."""

from pathlib import Path
from threading import Thread

import pytest
from hardware.native_fakes import LinuxHarness, WindowsHarness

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
from openaudiocopy.devices.hardware.service import HardwareService
from openaudiocopy.devices.hardware.windows.native import NativeCd as WindowsCd

from .helpers import TrayBackend, TrayConnection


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
