from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication, QCheckBox, QPushButton
from pytestqt.qtbot import QtBot
from support.playback_ui import close, window_for
from support.scripted_drive import ScriptedBackend
from support.writing import wave_file

from openaudiocopy.application.writing.project import open_files
from openaudiocopy.application.writing.service import WritingService
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.writing.devices import WriteCompletionAction
from openaudiocopy.demo.writing import FEATURES_UNDETERMINED, VirtualWriter
from openaudiocopy.devices.hardware.service import HardwareService
from openaudiocopy.devices.writing.completion import WriterTray
from openaudiocopy.ui.settings import SettingsDialog
from openaudiocopy.ui.workflows.recorders import show_recorder_features
from openaudiocopy.ui.writing.features import RecorderFeaturesWindow
from openaudiocopy.ui.writing.window import WritingWindow


@pytest.mark.parametrize(
    "setting,expected",
    [("reload", "Reloaded"), ("eject", "Ejected"), ("leave", "Left loaded")],
)
def test_configured_completion_runs_after_virtual_readback(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    setting: str,
    expected: str,
) -> None:
    main, _ = window_for(qtbot, tmp_path)
    notifications: list[bool] = []
    monkeypatch.setattr(QApplication, "beep", lambda: notifications.append(True))
    try:
        main.controller.settings.update(
            {"drive/writer/eject_mode": setting, "general/beep": True}
        )
        main.controller.execute("write_disc")
        window = main.document_windows[-1]
        assert isinstance(window, WritingWindow)
        qtbot.waitUntil(lambda: not window.busy and window.media is not None)
        source = tmp_path / "source.wav"
        wave_file(source, 300 * 588)
        window.set_project(open_files((source,), CancellationToken()))
        window.write.click()
        qtbot.waitUntil(lambda: window.last_result is not None, timeout=15000)
        assert window.last_result is not None
        assert window.last_result.verification_status == "Matched"
        assert window.last_result.completion_status == expected
        workspace = main.controller.virtual_workspace
        assert workspace is not None
        assert workspace.writer.tray_open == (setting == "eject")
        assert notifications == [True]
        window.reject()
    finally:
        close(qtbot, main)


def test_recorder_features_show_adapter_results_and_clear_on_failure(
    qtbot: QtBot, tmp_path: Path
) -> None:
    backend = VirtualWriter(tmp_path / "recorder")
    backend.media = replace(
        backend.media,
        capabilities=replace(
            backend.media.capabilities, cd_text=False, simulation=False
        ),
    )
    service = WritingService(backend, tmp_path / "jobs", backend.load, backend.reserve)
    window = RecorderFeaturesWindow(service)
    qtbot.addWidget(window)
    window.show()
    window.discover()
    qtbot.waitUntil(lambda: not window.busy and window.media is not None)
    assert not window.isModal()
    assert window.values["cd_text"].text() == "Unavailable"
    assert window.values["simulation"].text() == "Unavailable"
    assert window.values["indices"].text() == "Available"
    assert window.values["negative_prefix"].text() == "Unavailable"
    assert window.speed.count() == 4
    backend.tray_open = True
    window.inspect()
    qtbot.waitUntil(lambda: not window.busy)
    assert window.media is None
    assert all(label.text() == "—" for label in window.values.values())
    assert "tray is open" in window.status.text()
    window.reject()


def test_recorder_features_do_not_present_an_unanswered_feature_as_detected(
    qtbot: QtBot, tmp_path: Path
) -> None:
    backend = VirtualWriter(tmp_path / "recorder")
    backend.insert(FEATURES_UNDETERMINED, CancellationToken())
    service = WritingService(backend, tmp_path / "jobs", backend.load, backend.reserve)
    window = RecorderFeaturesWindow(service)
    qtbot.addWidget(window)
    window.show()
    window.discover()
    qtbot.waitUntil(lambda: not window.busy and window.media is not None)

    assert window.values["cd_text"].text() == "Not determined"
    assert window.values["codes"].text() == "Not determined"
    assert window.values["indices"].text() == "Available"
    assert window.values["negative_prefix"].text() == "Unavailable"
    window.reject()


def test_feature_workflow_uses_virtual_recorder(qtbot: QtBot, tmp_path: Path) -> None:
    main, _ = window_for(qtbot, tmp_path)
    try:
        show_recorder_features(main.controller)
        window = main.document_windows[-1]
        assert isinstance(window, RecorderFeaturesWindow)
        qtbot.waitUntil(lambda: not window.busy and window.media is not None)
        assert window.values["cd_text"].text() == "Available"
        assert window.values["negative_prefix"].text() == "Unavailable"
        window.reject()
    finally:
        close(qtbot, main)


def test_feature_inspection_preserves_pending_drive_settings(
    qtbot: QtBot, tmp_path: Path
) -> None:
    main, _ = window_for(qtbot, tmp_path)
    try:
        main.controller.execute("settings_drive")
        settings = main.active_dialog
        assert isinstance(settings, SettingsDialog)
        page = settings.pages["Writer"]
        correction = settings.writer_offset
        assert correction is not None
        correction.setValue(113)
        button = page.findChild(QPushButton, "writer_features")
        assert button is not None
        button.click()
        features = main.active_dialog
        assert isinstance(features, RecorderFeaturesWindow)
        qtbot.waitUntil(lambda: not features.busy and features.media is not None)
        assert features.isModal()
        # EAC's Apply ticks the Writer page's boxes; OK alone changes nothing.
        cd_text = page.controls["write_cd_text"]
        assert isinstance(cd_text, QCheckBox)
        cd_text.setChecked(False)
        assert features.apply_button.isVisible()
        assert features.close_button.text() == "OK"
        assert features.apply_button.isEnabled()
        assert features.media is not None
        supported = features.media.capabilities.cd_text
        features.apply_button.click()
        assert cd_text.isChecked() == bool(supported)
        cd_text.setChecked(not cd_text.isChecked())
        before = cd_text.isChecked()
        features.reject()
        assert cd_text.isChecked() == before
        assert main.active_dialog is settings
        assert correction.value() == 113
        settings.reject()
    finally:
        close(qtbot, main)


class TrayBackend(ScriptedBackend):
    def __init__(self) -> None:
        super().__init__()
        self.movements: list[tuple[bool, str | None]] = []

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
        if generation is not None and generation != self.snapshot.generation:
            raise DeviceError(DeviceErrorCode.MEDIA_CHANGED, "Disc replaced")
        self.movements.append((opened, generation))


def test_native_tray_action_checks_insertion_under_shared_lock() -> None:
    backend = TrayBackend()
    hardware = HardwareService(backend)
    tray = WriterTray(hardware)
    token = CancellationToken()
    device = backend.info.identifier
    with (
        hardware.reserve(device, token),
        pytest.raises(DeviceError, match="active session"),
    ):
        tray.finish(
            device, backend.snapshot.generation, WriteCompletionAction.EJECT, token
        )
    assert not backend.movements
    with pytest.raises(DeviceError, match="replaced"):
        tray.finish(device, "old-insertion", WriteCompletionAction.EJECT, token)
    assert not backend.movements
    tray.finish(
        device, backend.snapshot.generation, WriteCompletionAction.RELOAD, token
    )
    assert backend.movements == [(True, "insertion-1"), (False, None)]
    assert not backend.connections  # No TOC or audio read is needed for tray control.
