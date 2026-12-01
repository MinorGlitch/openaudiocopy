"""A main window on the quick virtual album, polled by hand for media tests."""

from dataclasses import replace
from pathlib import Path

from pytestqt.qtbot import QtBot

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.drive_speed import DriveSpeed
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from support.scripted_drive import FakeBackend, FakeConnection


def window_for(qtbot: QtBot, tmp_path: Path) -> MainWindow:
    window = MainWindow(
        settings=Preferences(tmp_path / "current.cfg"),
        library_path=tmp_path / "library.sqlite3",
    )
    qtbot.addWidget(window)
    window.controller.load_virtual("quick")
    window.controller.media.timer.stop()
    window.show()
    return window


def poll(qtbot: QtBot, window: MainWindow) -> None:
    monitor = window.controller.media
    monitor._refresh_list = False
    monitor.poll()
    qtbot.waitUntil(lambda: not monitor.busy)


class TrayBackend(FakeBackend):
    def __init__(self) -> None:
        super().__init__()
        self.commands: list[str] = []
        self.locked = False
        self.rate = 4200
        self.unlock_failures = 0
        self.reject_eject = False
        self.reject_speed = False

    def connect(self, identifier: str, cancel: CancellationToken) -> TrayConnection:
        cancel.check()
        assert identifier == self.info.identifier
        connection = TrayConnection(self)
        self.connections.append(connection)
        return connection

    def set_tray(
        self,
        identifier: str,
        cancel: CancellationToken,
        *,
        opened: bool,
        generation: str | None,
    ) -> None:
        cancel.check()
        assert identifier == self.info.identifier
        if generation is not None and self.snapshot.generation != generation:
            raise DeviceError(DeviceErrorCode.MEDIA_CHANGED, "Changed CD")
        if self.locked or self.reject_eject:
            raise DeviceError(DeviceErrorCode.BUSY, "Tray is busy")
        self.commands.append("eject" if opened else "close")
        self.error = DeviceErrorCode.NO_MEDIA if opened else None
        self.snapshot = replace(
            self.snapshot, generation=self.snapshot.generation + "x"
        )


class TrayConnection(FakeConnection):
    def __init__(self, backend: TrayBackend) -> None:
        super().__init__(backend)
        self.tray_backend = backend
        self.owns_lock = False

    def set_tray_locked(self, locked: bool, cancel: CancellationToken) -> None:
        cancel.check()
        if not locked and self.tray_backend.unlock_failures:
            self.tray_backend.unlock_failures -= 1
            raise DeviceError(DeviceErrorCode.READ_FAILED, "Unlock failed")
        self.owns_lock = locked
        self.tray_backend.locked = locked
        self.tray_backend.commands.append("lock" if locked else "unlock")

    def read_speed(self, cancel: CancellationToken) -> DriveSpeed:
        cancel.check()
        return DriveSpeed(self.tray_backend.rate)

    def set_read_speed(self, kbps: int | None, cancel: CancellationToken) -> None:
        cancel.check()
        self.tray_backend.commands.append(f"speed:{kbps}")
        if self.tray_backend.reject_speed:
            raise DeviceError(DeviceErrorCode.READ_FAILED, "Speed command failed")
        self.tray_backend.rate = 4200 if kbps is None else kbps

    def close(self) -> None:
        if self.owns_lock:
            self.set_tray_locked(False, CancellationToken())
        super().close()
