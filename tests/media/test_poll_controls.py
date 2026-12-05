"""Passive media checks keep the toolbar usable and yield before user actions."""

from dataclasses import replace
from pathlib import Path
from threading import Event

import pytest
from pytestqt.qtbot import QtBot
from support.media import window_for

from openaudiocopy.application.media import MediaUpdate
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.devices.hardware.capabilities import HardwareIdentity
from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.devices.hardware.interfaces import DeviceListing
from openaudiocopy.devices.hardware.service import HardwareService
from openaudiocopy.ui import media_controller


@pytest.mark.parametrize("operation", ["discover", "poll"])
def test_background_checks_keep_controls_and_loaded_disc_stable(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
) -> None:
    window = window_for(qtbot, tmp_path)
    controller = window.controller
    monitor = controller.media
    hardware = monitor.hardware
    drive, disc = controller.audio_drive, controller.disc
    disc.title = "Unsaved album title"
    entered, release = Event(), Event()
    discover = hardware.discover
    check_disc = media_controller.check_disc

    def wait_for_check(cancel: CancellationToken) -> None:
        entered.set()
        assert release.wait(5)
        cancel.check()

    def delayed_discovery(cancel: CancellationToken) -> tuple[DeviceListing, ...]:
        wait_for_check(cancel)
        return discover(cancel)

    def delayed_poll(
        service: HardwareService,
        identifier: str,
        current: HardwareDrive | None,
        cancel: CancellationToken,
        **known: HardwareIdentity | None,
    ) -> MediaUpdate:
        wait_for_check(cancel)
        return check_disc(service, identifier, current, cancel, **known)

    if operation == "discover":
        monkeypatch.setattr(hardware, "discover", delayed_discovery)
    else:
        monkeypatch.setattr(media_controller, "check_disc", delayed_poll)

    selector = window.drive.selector
    changes: list[int] = []
    resets: list[bool] = []
    selector.currentIndexChanged.connect(changes.append)
    selector.model().modelReset.connect(lambda: resets.append(True))

    try:
        for _ in range(2):
            entered.clear()
            release.clear()
            monitor._refresh_list = operation == "discover"
            monitor.poll()
            qtbot.waitUntil(entered.is_set)

            assert selector.isEnabled()
            assert window.drive.buttons["eject"].isEnabled()
            assert controller.audio_drive is drive and controller.disc is disc

            release.set()
            qtbot.waitUntil(lambda: not monitor.busy)
            assert selector.isEnabled()
            assert window.drive.buttons["eject"].isEnabled()
            assert controller.audio_drive is drive and controller.disc is disc
            assert disc.title == "Unsaved album title"
        assert not changes and not resets
    finally:
        release.set()
        qtbot.waitUntil(lambda: not monitor.busy)
        window.close()


@pytest.mark.parametrize("operation", ["discover", "poll"])
@pytest.mark.parametrize("action", ["eject", "select"])
def test_toolbar_action_waits_for_background_worker_to_release_drive(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
    action: str,
) -> None:
    window = window_for(qtbot, tmp_path)
    controller = window.controller
    monitor = controller.media
    workspace = controller.virtual_workspace
    assert workspace is not None
    entered, release = Event(), Event()
    selected: list[tuple[str, bool]] = []

    def pending_check(cancel: CancellationToken) -> None:
        entered.set()
        # Model a native call that cannot observe cancellation until it returns.
        assert release.wait(5)
        cancel.check()

    if action == "select":
        listing = monitor.hardware.discover(CancellationToken())[0]
        other = replace(
            listing,
            info=replace(listing.info, identifier="other-drive", name="Other drive"),
        )
        monitor.update_discovered_drives((listing, other))
        monkeypatch.setattr(
            monitor,
            "_select",
            lambda identifier: selected.append((identifier, monitor.runner.busy)),
        )

    try:
        monitor._start(operation, pending_check)
        qtbot.waitUntil(entered.is_set)
        assert window.drive.selector.isEnabled()
        assert window.drive.buttons["eject"].isEnabled()

        if action == "eject":
            window.drive.buttons["eject"].click()
        else:
            selector = window.drive.selector
            index = selector.findData("other-drive")
            selector.setCurrentIndex(index)
            selector.activated.emit(index)

        assert not window.drive.selector.isEnabled()
        assert not window.drive.buttons["eject"].isEnabled()
        assert not selected and not workspace.backend.tray_commands
        release.set()
        qtbot.waitUntil(lambda: not monitor.busy)

        if action == "eject":
            assert workspace.backend.tray_commands == ["eject"]
            assert workspace.backend.removed and controller.audio_drive is None
        else:
            assert selected == [("other-drive", False)]
    finally:
        release.set()
        qtbot.waitUntil(lambda: not monitor.busy)
        window.close()
