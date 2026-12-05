"""Real Qt workflows against the isolated virtual drive and ordinary workers."""

from dataclasses import replace
from pathlib import Path
from threading import Event

import pytest
from PySide6.QtWidgets import QLineEdit
from pytestqt.qtbot import QtBot
from support.media import poll, window_for
from support.playback import Output, Source, region
from support.scripted_drive import ScriptedBackend

from openaudiocopy.application.metadata import MetadataService
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.playback.model import Playlist
from openaudiocopy.demo.backend import DemoConnection
from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.devices.hardware.interfaces import DeviceListing
from openaudiocopy.devices.hardware.service import HardwareService
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult
from openaudiocopy.ui.workflows.metadata import MetadataDialog


def test_toolbar_eject_close_and_reinsert_use_real_virtual_commands(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window = window_for(qtbot, tmp_path)
    controller = window.controller
    workspace = controller.virtual_workspace
    assert workspace is not None
    initial = controller.audio_drive
    assert initial is not None
    try:
        window.drive.buttons["eject"].click()
        qtbot.waitUntil(lambda: not controller.media.busy)
        assert workspace.backend.removed
        assert not window.model.rowCount()
        assert controller.virtual_workspace is workspace
        assert window.drive.buttons["eject"].toolTip() == "Close tray"
        window.drive.buttons["eject"].click()
        qtbot.waitUntil(lambda: controller.audio_drive is not None)
        qtbot.waitUntil(lambda: not controller.media.busy)
        assert controller.audio_drive is not None
        assert controller.audio_drive.layout.media_id != initial.layout.media_id
        assert window.model.rowCount() == len(workspace.album.seconds)
        assert controller.disc.title == workspace.record.metadata.title
        assert workspace.backend.tray_commands == ["eject", "close"]
    finally:
        window.close()


def test_failed_eject_keeps_loaded_disc_and_allows_retry(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window = window_for(qtbot, tmp_path)
    controller = window.controller
    workspace = controller.virtual_workspace
    assert workspace is not None
    initial = controller.audio_drive
    try:
        workspace.backend.tray_error = DeviceErrorCode.BUSY
        window.drive.buttons["eject"].click()
        qtbot.waitUntil(lambda: not controller.media.busy)
        assert controller.audio_drive is initial and not workspace.backend.removed
        assert "failed" in window.profiles.notice.text()
        workspace.backend.tray_error = None
        window.drive.buttons["eject"].click()
        qtbot.waitUntil(lambda: not controller.media.busy)
        assert workspace.backend.removed and controller.audio_drive is None
    finally:
        window.close()


def test_poll_keeps_edits_and_discovered_geometry_on_same_insertion(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window = window_for(qtbot, tmp_path)
    controller = window.controller
    disc = controller.disc
    disc.title = "My edits"
    initial = controller.audio_drive
    try:
        poll(qtbot, window)
        assert controller.disc is disc and controller.audio_drive is initial
        assert disc.title == "My edits"
    finally:
        window.close()


def test_removed_disc_closes_metadata_review_and_cannot_apply_old_result(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window = window_for(qtbot, tmp_path)
    controller = window.controller
    workspace = controller.virtual_workspace
    assert workspace is not None
    try:
        controller.execute("get_metadata")
        dialog = window.active_dialog
        assert isinstance(dialog, TaskDialog)
        qtbot.waitUntil(lambda: not dialog.busy)
        workspace.backend.simulate_media_change("remove")
        poll(qtbot, window)
        qtbot.waitUntil(lambda: window.active_dialog is None)
        assert controller.audio_drive is None and not window.model.rowCount()
        workspace.backend.simulate_media_change("insert")
        poll(qtbot, window)
        assert controller.audio_drive is not None
    finally:
        window.close()


def test_disconnect_reconnect_and_same_toc_replacement(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window = window_for(qtbot, tmp_path)
    controller = window.controller
    workspace = controller.virtual_workspace
    assert workspace is not None
    old = controller.audio_drive
    assert old is not None
    try:
        workspace.backend.simulate_media_change("disconnect")
        poll(qtbot, window)
        assert controller.audio_drive is None
        workspace.backend.simulate_media_change("reconnect")
        poll(qtbot, window)
        assert controller.audio_drive is not None
        assert controller.audio_drive.layout.media_id != old.layout.media_id
        current = controller.audio_drive
        workspace.backend.snapshot = replace(
            workspace.backend.snapshot, generation="new"
        )
        poll(qtbot, window)
        assert controller.audio_drive is not None
        assert controller.audio_drive.layout.media_id != current.layout.media_id
    finally:
        window.close()


def test_pending_poll_hands_off_and_shutdown_waits_for_worker(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window = window_for(qtbot, tmp_path)
    controller = window.controller
    entered = Event()
    actions: list[str] = []

    def wait(cancel: CancellationToken) -> None:
        entered.set()
        cancel.wait(5)

    controller.media._start("poll", wait)
    qtbot.waitUntil(entered.is_set)
    assert controller.playback.handoff(lambda: actions.append("ready"))
    qtbot.waitUntil(lambda: actions == ["ready"])
    assert not controller.media.busy
    entered.clear()
    controller.media._start("poll", wait)
    qtbot.waitUntil(entered.is_set)
    window.close()
    qtbot.waitUntil(lambda: not window.isVisible() and not controller.media.busy)


def test_old_worker_result_cannot_replace_selected_workspace(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window = window_for(qtbot, tmp_path)
    controller = window.controller
    monitor = controller.media
    try:
        monitor._request_revision = monitor._revision - 1
        monitor._operation = "eject"
        current = controller.audio_drive
        monitor._finished(TaskResult())
        assert controller.audio_drive is current
    finally:
        window.close()


def test_unreadable_disc_still_has_an_eject_command(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window = window_for(qtbot, tmp_path)
    controller = window.controller
    workspace = controller.virtual_workspace
    assert workspace is not None
    try:
        controller.media._clear("Cannot read disc")
        controller.media.media_present = True
        controller.media.refresh_controls()
        window.drive.buttons["eject"].click()
        qtbot.waitUntil(lambda: not controller.media.busy)
        assert workspace.backend.removed
        assert workspace.backend.tray_commands == ["eject"]
    finally:
        window.close()


class AppearingBackend(ScriptedBackend):
    def __init__(self) -> None:
        super().__init__()
        self.present = False
        self.discoveries = 0

    def discover(self, cancel: CancellationToken) -> tuple[DeviceListing, ...]:
        cancel.check()
        self.discoveries += 1
        return super().discover(cancel) if self.present else ()


def test_first_drive_connected_after_empty_startup_is_detected(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)
    backend = AppearingBackend()
    controller = window.controller
    controller.hardware = HardwareService(backend)
    monitor = controller.media
    monitor.timer.stop()
    window.show()
    try:
        monitor.poll()
        qtbot.waitUntil(lambda: not monitor.busy)
        assert monitor.identifier is None
        assert backend.discoveries == 1

        backend.present = True
        monitor.poll()
        qtbot.waitUntil(lambda: not monitor.busy)
        assert backend.discoveries == 2
        assert controller.audio_drive is not None
        assert controller.audio_drive.info.identifier == backend.info.identifier
    finally:
        window.close()


def test_virtual_reinsertion_uses_latest_saved_library_record(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window = window_for(qtbot, tmp_path)
    controller = window.controller
    workspace = controller.virtual_workspace
    assert workspace is not None
    saved = replace(
        workspace.record,
        metadata=replace(workspace.record.metadata, title="User's saved title"),
    )
    MetadataService(workspace.library_path, None).save(saved, CancellationToken())
    controller._apply_library_record(saved)
    try:
        controller.transport("eject")
        qtbot.waitUntil(lambda: not controller.media.busy)
        assert controller.audio_drive is None

        # Closing the tray is followed by a check that loads the CD again.
        controller.transport("eject")
        qtbot.waitUntil(lambda: controller.audio_drive is not None, timeout=10000)
        assert controller.disc.title == saved.metadata.title
    finally:
        window.close()


def test_pending_tray_command_finishes_before_deferred_operation(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window = window_for(qtbot, tmp_path)
    controller = window.controller
    drive = controller.audio_drive
    workspace = controller.virtual_workspace
    assert isinstance(drive, HardwareDrive) and workspace is not None
    entered, release = Event(), Event()
    actions: list[bool] = []

    def eject(cancel: CancellationToken) -> None:
        entered.set()
        release.wait(5)
        drive.eject(cancel)

    try:
        controller.media._start("eject", eject)
        qtbot.waitUntil(entered.is_set)
        assert controller.playback.handoff(
            lambda: actions.append(controller.audio_drive is None)
        )
        release.set()
        qtbot.waitUntil(lambda: bool(actions))
        assert workspace.backend.removed
        assert actions == [True]
    finally:
        release.set()
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible())


def test_poll_handoff_still_waits_for_playback_that_started_during_poll(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window = window_for(qtbot, tmp_path)
    controller = window.controller
    service = controller.playback.service
    service._worker.factory = Output
    source = Source()
    source.block = True
    entered = Event()
    actions: list[bool] = []

    def poll(cancel: CancellationToken) -> None:
        entered.set()
        cancel.wait(5)

    try:
        controller.media._start("poll", poll)
        qtbot.waitUntil(entered.is_set)
        service.play(source, Playlist((region(0, 100000),), ("Blocked read",)))
        qtbot.waitUntil(lambda: source.active == 1)
        assert controller.playback.handoff(lambda: actions.append(not service.busy))
        qtbot.waitUntil(lambda: not controller.media.busy)
        assert not actions
        source.released.set()
        qtbot.waitUntil(lambda: bool(actions))
        assert actions == [True]
    finally:
        source.released.set()
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible())


def test_disc_changed_during_folder_selection_does_not_extract_replacement(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = window_for(qtbot, tmp_path)
    controller = window.controller
    workspace = controller.virtual_workspace
    original = controller.audio_drive
    assert workspace is not None and original is not None
    started: list[tuple[str, tuple[int, ...]]] = []
    window.model.check_all(False)
    window.model.tracks[0].checked = True

    def choose_directory() -> Path:
        # A file chooser runs an event loop while the user chooses a folder.
        workspace.backend.simulate_media_change("insert")
        controller.media._refresh_list = False
        controller.media.poll()
        qtbot.waitUntil(lambda: not controller.media.busy)
        assert controller.audio_drive is not None
        assert controller.audio_drive.layout.media_id != original.layout.media_id
        return tmp_path

    def start(_directory: Path, **_kwargs: object) -> None:
        assert controller.audio_drive is not None
        started.append(
            (
                controller.audio_drive.layout.media_id,
                tuple(
                    track.number for track in controller.disc.tracks if track.checked
                ),
            )
        )

    monkeypatch.setattr(controller, "_choose_output_directory", choose_directory)
    monkeypatch.setattr(controller, "start_extraction", start)
    try:
        controller._extract("copy_wav")
        assert not started
    finally:
        window.close()


@pytest.mark.parametrize(
    "error_code",
    (
        DeviceErrorCode.TIMEOUT,
        DeviceErrorCode.READ_FAILED,
        DeviceErrorCode.INVALID_RESPONSE,
    ),
)
@pytest.mark.parametrize("review_open", (False, True))
def test_transient_poll_failure_preserves_edits_on_the_same_insertion(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error_code: DeviceErrorCode,
    review_open: bool,
) -> None:
    window = window_for(qtbot, tmp_path)
    controller = window.controller
    drive, disc = controller.audio_drive, controller.disc
    title = window.metadata.fields["title"]
    assert isinstance(title, QLineEdit)
    title.selectAll()
    qtbot.keyClicks(title, "Unsaved album title")
    assert disc.title == "Unsaved album title"
    assert window.model.rowCount() == 6
    original = DemoConnection.media_generation
    failed = False

    def read_generation(self: DemoConnection, cancel: CancellationToken) -> str:
        nonlocal failed
        if not failed:
            failed = True
            raise DeviceError(error_code, "Transient status failure")
        return original(self, cancel)

    monkeypatch.setattr(DemoConnection, "media_generation", read_generation)
    try:
        dialog = None
        if review_open:
            controller.execute("get_metadata")
            dialog = window.active_dialog
            assert isinstance(dialog, MetadataDialog)
            qtbot.waitUntil(lambda: not dialog.busy)
            assert dialog.can_apply()

        for check_failed in (True, False):
            controller.media._refresh_list = False
            controller.media.poll()
            qtbot.waitUntil(lambda: not controller.media.busy)
            assert controller.media.check_failed is check_failed
            assert controller.audio_drive is drive
            assert controller.disc is disc
            assert controller.disc.title == "Unsaved album title"
            assert title.text() == "Unsaved album title"
            assert window.model.rowCount() == 6
            assert controller.media.media_present is True
            if dialog is not None:
                assert window.active_dialog is dialog
                assert dialog.can_apply() is not check_failed

        assert failed
    finally:
        window.close()


def test_reconnected_drive_with_new_identifier_preserves_virtual_isolation(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window = window_for(qtbot, tmp_path)
    controller = window.controller
    workspace = controller.virtual_workspace
    assert workspace is not None
    backend = workspace.backend
    try:
        backend.simulate_media_change("disconnect")
        controller.media._refresh_list = False
        controller.media.poll()
        qtbot.waitUntil(lambda: not controller.media.busy)
        assert controller.audio_drive is None

        identifier = "virtual:reconnected"
        backend.info = replace(backend.info, identifier=identifier)
        backend.simulate_media_change("reconnect")
        controller.media.poll()
        qtbot.waitUntil(lambda: controller.audio_drive is not None)
        qtbot.waitUntil(lambda: not controller.media.busy)
        assert controller.audio_drive is not None
        assert controller.audio_drive.info.identifier == identifier
        assert window.drive.selector.currentData() == identifier
        assert controller.virtual_workspace is workspace
        assert controller.resources is workspace.resources
        assert controller.persistence.library_path == workspace.library_path
    finally:
        window.close()
