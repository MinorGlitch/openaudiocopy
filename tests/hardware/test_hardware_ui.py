"""Device selection remains responsive and hands real geometry to the controller."""

from dataclasses import replace
from pathlib import Path
from threading import Event, get_ident

import pytest
from pytestqt.qtbot import QtBot
from support.scripted_drive import ScriptedBackend, full_toc

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.devices.hardware import HardwareService, service
from openaudiocopy.devices.hardware.interfaces import DeviceListing
from openaudiocopy.devices.hardware.service import (
    platform_backend as real_platform_backend,
)
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.workflows.hardware import HardwareDialog


def test_load_hardware_through_menu_keeps_data_tracks_out_of_audio_selection(
    qtbot: QtBot, tmp_path: Path
) -> None:
    backend = ScriptedBackend()
    backend.snapshot = replace(
        backend.snapshot, toc=full_toc(((1, 0, False), (2, 4, True)))
    )
    window = MainWindow(
        settings=Preferences(tmp_path / "current.cfg"),
        library_path=tmp_path / "library.sqlite",
    )
    qtbot.addWidget(window)
    window.controller.hardware = HardwareService(backend)
    window.menus.actions["hardware_drives"].trigger()
    dialog = window.active_dialog
    assert isinstance(dialog, HardwareDialog)
    qtbot.waitUntil(dialog.load_button.isEnabled)
    dialog.load_button.click()
    qtbot.waitUntil(lambda: window.controller.audio_drive is not None)

    assert window.model.rowCount() == 1
    assert window.drive.selector.currentText() == backend.info.name
    assert window.controller.audio_drive is not None
    assert len(window.controller.audio_drive.layout.tracks) == 2
    assert all(connection.closed for connection in backend.connections)
    window.close()


def test_discovery_runs_off_gui_thread_and_close_waits_for_cleanup(
    qtbot: QtBot,
) -> None:
    entered = Event()
    worker_ids: list[int] = []
    gui_thread = get_ident()

    class WaitingBackend(ScriptedBackend):
        def discover(self, cancel: CancellationToken) -> tuple[DeviceListing, ...]:
            worker_ids.append(get_ident())
            entered.set()
            cancel.wait(5)
            return ()

    dialog = HardwareDialog(HardwareService(WaitingBackend()))
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(entered.is_set)
    assert dialog.busy and worker_ids != [gui_thread]
    dialog.reject()
    qtbot.waitUntil(lambda: not dialog.busy and not dialog.isVisible())


def test_unsupported_platform_reports_an_error_without_loading_a_source(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "openaudiocopy.devices.hardware.service.sys.platform", "unsupported-test-os"
    )
    # The real platform choice, which names no drive on an unknown system.
    monkeypatch.setattr(service, "platform_backend", real_platform_backend)
    dialog = HardwareDialog(HardwareService())
    qtbot.addWidget(dialog)
    qtbot.waitUntil(lambda: "not been implemented" in dialog.status.text())
    assert dialog.selected_drive is None
    assert not dialog.load_button.isEnabled()
    dialog.reject()


def test_dismissed_picker_does_not_start_deferred_discovery(qtbot: QtBot) -> None:
    calls = []

    class Backend(ScriptedBackend):
        def discover(self, cancel: CancellationToken) -> tuple[DeviceListing, ...]:
            calls.append("discover")
            return super().discover(cancel)

    dialog = HardwareDialog(HardwareService(Backend()))
    qtbot.addWidget(dialog)
    dialog.reject()
    qtbot.wait(20)
    assert calls == []
    assert not dialog.busy


def test_drive_diagnostics_are_secondary_to_loading(qtbot: QtBot) -> None:
    dialog = HardwareDialog(HardwareService(ScriptedBackend()))
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(dialog.load_button.isEnabled)
    assert not dialog.options.isVisible()
    assert dialog.load_button.isVisible()
    dialog.options_button.click()
    assert dialog.probe_button.isVisible()
    assert dialog.features_button.isVisible()
    dialog.options_button.click()
    assert not dialog.options.isVisible()
    dialog.reject()
