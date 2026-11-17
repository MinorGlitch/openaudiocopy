"""Real Qt workflows against the isolated virtual drive and ordinary workers."""

from dataclasses import replace
from pathlib import Path
from threading import Event

from pytestqt.qtbot import QtBot

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceErrorCode
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult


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
