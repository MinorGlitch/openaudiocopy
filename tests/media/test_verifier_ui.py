"""Independent disc-lifecycle regressions through the real Qt controller."""

from dataclasses import replace
from pathlib import Path
from threading import Event

import pytest
from hardware.fakes import FakeBackend
from playback.test_playback import Output, Source, region
from PySide6.QtWidgets import QLineEdit
from pytestqt.qtbot import QtBot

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
from openaudiocopy.ui.workflows.metadata import MetadataDialog

from .test_ui import window_for


class AppearingBackend(FakeBackend):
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

        controller.transport("eject")
        qtbot.waitUntil(lambda: not controller.media.busy)
        assert controller.audio_drive is not None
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
        backend.hardware_identity = replace(
            backend.hardware_identity, device_id=identifier
        )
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
