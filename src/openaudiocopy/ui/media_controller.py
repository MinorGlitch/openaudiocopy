"""Asynchronous drive selection, disc changes and tray controls."""

from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QSignalBlocker, QTimer

from openaudiocopy.application.media import MediaUpdate, check_disc
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceErrorCode
from openaudiocopy.core.models.disc import DriveInfo
from openaudiocopy.devices.hardware.capabilities import HardwareIdentity
from openaudiocopy.devices.hardware.detection.strategy import configure
from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.devices.hardware.interfaces import DeviceListing
from openaudiocopy.devices.hardware.service import HardwareService
from openaudiocopy.ui.state import Disc
from openaudiocopy.ui.task_runner import TaskResult, TaskRunner

if TYPE_CHECKING:
    from openaudiocopy.ui.controller import WindowController


class MediaController(QObject):
    def __init__(self, controller: WindowController) -> None:
        super().__init__(controller)
        self.controller = controller
        self.window = controller.window
        self.runner = TaskRunner(self)
        self._identifier: str | None = None
        # The selected drive's identity, with or without a disc in it.
        self.drive_identity: HardwareIdentity | None = None
        self.media_present: bool | None = None
        self.check_failed = False
        self._revision = 0
        self._request_revision = 0
        self._operation = ""
        self._pending: Callable[[], None] | None = None
        self._listings: tuple[DeviceListing, ...] = ()
        self._refresh_list = True
        self.timer = QTimer(self)
        self.timer.setInterval(2000)
        self.timer.timeout.connect(self.poll)
        self.runner.completed.connect(self._finished)
        self.window.drive.selector.activated.connect(self.select)
        self.timer.start()

    @property
    def identifier(self) -> str | None:
        """The selected drive."""
        return self._identifier

    @identifier.setter
    def identifier(self, value: str | None) -> None:
        if value != self._identifier:
            self.drive_identity = None
        self._identifier = value

    @property
    def selected_info(self) -> DriveInfo | None:
        return next(
            (
                item.info
                for item in self._listings
                if item.info.identifier == self._identifier
            ),
            None,
        )

    @property
    def busy(self) -> bool:
        return self.runner.busy or self._pending is not None

    @property
    def hardware(self) -> HardwareService:
        workspace = self.controller.virtual_workspace
        return workspace.hardware if workspace else self.controller.hardware

    def loaded(self, drive: HardwareDrive) -> None:
        self.identifier = drive.info.identifier
        self.drive_identity = drive.identity
        self.media_present = True
        self.check_failed = False
        self._revision += 1
        retained = [
            item for item in self._listings if item.info.virtual == drive.info.virtual
        ]
        matching = next(
            (
                item
                for item in retained
                if item.info.identifier == drive.info.identifier
            ),
            None,
        )
        if matching is None:
            retained.append(DeviceListing(drive.info, True))
        else:
            retained[retained.index(matching)] = replace(
                matching,
                info=drive.info,
                media_present=True,
            )
        self._listings = tuple(retained)
        self._refresh_list = True
        self.refresh_controls()

    def update_discovered_drives(self, devices: tuple[DeviceListing, ...]) -> None:
        """Reuse the complete discovery identity from a setup/load workflow."""
        self._listings = devices
        self.refresh_controls()

    def forget(self) -> None:
        self.identifier = None
        self.media_present = None
        self.check_failed = False
        self._revision += 1
        self._listings = ()
        self._refresh_list = True
        self.refresh_controls()

    def handoff(self, action: Callable[[], None]) -> bool:
        if self.runner.busy:
            self._pending = action
            if self._operation not in ("eject", "close"):
                self.runner.cancel()
            self.refresh_controls()
            return True
        return False

    def shutdown(self) -> bool:
        self.timer.stop()
        self._pending = None
        self.runner.cancel()
        return not self.runner.busy

    def _start(
        self, operation: str, action: Callable[[CancellationToken], object]
    ) -> None:
        self._operation = operation
        self._request_revision = self._revision
        self.runner.start(action)
        self.refresh_controls()

    def poll(self) -> None:
        if self.busy or self.window.closing or not self.window.isVisible():
            return
        if getattr(self.window.active_dialog, "owns_drive_setup", False):
            return
        if self.controller.playback.service.busy or self.controller.engine.reading:
            return
        # Sessions reject concurrent polling cheaply through their existing lock.
        # Discovery also checks empty drives, so defer it during user operations.
        idle = not self.controller.workspaces.busy and self.window.active_dialog is None
        hardware = self.hardware
        if idle and (self._refresh_list or self.identifier is None):
            self._refresh_list = False
            self._start("discover", hardware.discover)
        elif self.identifier is not None:
            drive = self.controller.audio_drive
            current = drive if isinstance(drive, HardwareDrive) else None
            identifier, known = self.identifier, self.drive_identity
            self._start(
                "poll",
                lambda cancel: check_disc(
                    hardware, identifier, current, cancel, known=known
                ),
            )
            self._refresh_list = True

    def select(self, index: int) -> None:
        identifier = self.window.drive.selector.itemData(index)
        if not isinstance(identifier, str) or identifier == self.identifier:
            return
        if self.controller.workspaces.busy or self.window.closing:
            self.refresh_controls()
            return
        if self.controller.playback.handoff(lambda: self._select(identifier)):
            return
        self._select(identifier)

    def _select(self, identifier: str) -> None:
        self.identifier = identifier
        listing = next(
            (item for item in self._listings if item.info.identifier == identifier),
            None,
        )
        self.media_present = listing.media_present if listing is not None else None
        self._revision += 1
        self._clear("Reading CD…")
        self._refresh_list = False
        self.poll()

    def tray(self) -> None:
        if self.window.closing or self.controller.engine.reading:
            return
        if self.window.active_dialog is not None:
            return
        if self.controller.playback.handoff(self.tray):
            return
        drive = self.controller.audio_drive
        if isinstance(drive, HardwareDrive):
            self._start("eject", drive.eject)
        elif self.identifier is not None:
            hardware, identifier = self.hardware, self.identifier
            if self.media_present is False:
                self._start(
                    "close", lambda cancel: hardware.close_tray(identifier, cancel)
                )
            else:
                self._start("eject", lambda cancel: hardware.eject(identifier, cancel))

    def _clear(self, message: str) -> None:
        self.controller.insertion.dismiss()
        self.controller.audio_drive = None
        self.controller._set_disc(Disc())
        self.window.profiles.notice.setText(message)
        self.refresh_controls()

    def _changed(self, update: MediaUpdate) -> None:
        if update.identity is not None:
            self.drive_identity = update.identity
        if update.error == DeviceErrorCode.BUSY:
            return
        if update.error not in (
            None,
            DeviceErrorCode.NO_MEDIA,
            DeviceErrorCode.NOT_AUDIO,
            DeviceErrorCode.DISCONNECTED,
            DeviceErrorCode.MEDIA_CHANGED,
        ):
            self.check_failed = True
            self.window.profiles.notice.setText(f"Could not check CD: {update.message}")
            return
        self.check_failed = False
        if update.error in (DeviceErrorCode.NO_MEDIA, DeviceErrorCode.DISCONNECTED):
            self.media_present = False
        elif update.drive is not None or update.error == DeviceErrorCode.NOT_AUDIO:
            # A DVD or blank CD-R is still a disc: the tray button ejects it.
            self.media_present = True
        current = self.controller.audio_drive
        if (
            update.drive is not None
            and current is not None
            and update.drive.layout.media_id == current.layout.media_id
        ):
            return
        if current is not None:
            self.controller.playback.disc_removed(current.layout.media_id)
            self._clear(update.message or "CD changed")
            self.window.disc_removed(current.layout.media_id)
        if update.drive is None:
            self.window.profiles.notice.setText(update.message)
            return
        if self.controller.workspaces.busy or self.window.active_dialog is not None:
            return  # Load the new insertion once the current view has settled.
        drive = update.drive
        workspace = self.controller.virtual_workspace
        try:
            if workspace is not None:
                drive = workspace.prepare_drive(drive)
            else:
                saved = self.controller.drive_capabilities.load(drive.identity)
                if saved is not None:
                    drive = configure(drive, saved)
            self.controller.load_drive(
                drive,
                workspace=workspace,
                record=workspace.load_record() if workspace is not None else None,
            )
        except (OSError, ValueError) as error:
            self.window.profiles.notice.setText(
                f"Could not load saved disc settings: {error}"
            )

    def _finished(self, result: TaskResult) -> None:
        if self.window.closing:
            return
        action, self._pending = self._pending, None
        if self._request_revision != self._revision:
            self.refresh_controls()
            return
        if result.error:
            if self._operation in ("eject", "close"):
                self.window.profiles.notice.setText(result.error)
            elif self._operation == "poll":
                self.check_failed = True
                self.window.profiles.notice.setText(
                    f"Could not check CD: {result.error}"
                )
        elif not result.cancelled:
            if self._operation == "discover":
                if isinstance(result.value, tuple):
                    self._listings = result.value
                    if self.identifier is None and self._listings:
                        self.identifier = self._listings[0].info.identifier
                    elif (
                        self.controller.audio_drive is None
                        and len(self._listings) == 1
                        and self.identifier != self._listings[0].info.identifier
                    ):
                        self.identifier = self._listings[0].info.identifier
                        self._revision += 1
                    listing = next(
                        (
                            d
                            for d in self._listings
                            if d.info.identifier == self.identifier
                        ),
                        None,
                    )
                    if listing is not None and not listing.unavailable_reason:
                        self.media_present = listing.media_present
                    if self.identifier is not None:
                        QTimer.singleShot(0, self.poll)
            elif isinstance(result.value, MediaUpdate):
                self._changed(result.value)
            elif self._operation == "eject":
                self.media_present = False
                self._clear("CD ejected")
            elif self._operation == "close":
                self.window.profiles.notice.setText("Tray closed; waiting for CD…")
                self._refresh_list = False
                QTimer.singleShot(0, self.poll)
        self.refresh_controls()
        if action is not None:
            action()

    def refresh_controls(self) -> None:
        selector = self.window.drive.selector
        choices: list[tuple[str, str | None]] = [
            (self.controller.drive_names.label(listing), listing.info.identifier)
            for listing in self._listings
        ]
        if self.identifier is not None and all(
            key != self.identifier for _, key in choices
        ):
            choices.append(("Disconnected drive", self.identifier))
        if not choices:
            choices.append(("No CD drive connected", None))
        with QSignalBlocker(selector):
            existing = [
                (selector.itemText(i), selector.itemData(i))
                for i in range(selector.count())
            ]
            if existing != choices:
                selector.clear()
                for name, identifier in choices:
                    selector.addItem(name, identifier)
            index = selector.findData(self.identifier)
            selector.setCurrentIndex(max(0, index))
        # Passive checks yield through handoff() when the user selects a drive
        # or moves its tray. Only that action locks the controls, not each poll.
        action_pending = self._pending is not None or (
            self.runner.busy and self._operation not in ("discover", "poll")
        )
        available = (
            not self.window.closing
            and not self.controller.engine.reading
            and not action_pending
        )
        selector.setEnabled(available and not self.controller.workspaces.busy)
        button = self.window.drive.buttons["eject"]
        button.setEnabled(available and self.identifier is not None)
        label = "Close tray" if self.media_present is False else "Eject CD"
        button.setToolTip(label)
        button.setAccessibleName(label)
