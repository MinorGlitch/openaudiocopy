from dataclasses import replace
from pathlib import Path

import pytest
from playback.test_ui import close, window_for
from PySide6.QtWidgets import QPushButton, QSpinBox
from pytestqt.qtbot import QtBot

from openaudiocopy.application.writing.project import open_files
from openaudiocopy.application.writing.service import WritingService
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.demo.writing import VirtualWriter
from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.devices.writing.offsets import WriterOffset, WriterOffsetOrigin
from openaudiocopy.preferences.model import DrivePreset, Profile, SettingsSnapshot
from openaudiocopy.ui.settings.dialog import SettingsDialog
from openaudiocopy.ui.workflows.recorders import recording_context, writer_offsets
from openaudiocopy.ui.writing.calibration import CalibrationWindow
from openaudiocopy.ui.writing.window import WritingWindow

from .test_preparation import wave_file


def test_writer_settings_load_and_replace_selected_drive_correction(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, _ = window_for(qtbot, tmp_path)
    controller = window.controller
    try:
        drive = controller.audio_drive
        assert isinstance(drive, HardwareDrive) and drive.identity is not None
        store = writer_offsets(controller)
        store.save(WriterOffset(identity=drive.identity, frames=113))
        controller.execute("settings_drive")
        dialog = window.active_dialog
        assert isinstance(dialog, SettingsDialog)
        control = dialog.pages["Writer"].controls["offset"]
        assert isinstance(control, QSpinBox)
        assert control.value() == 113
        control.setValue(-47)
        dialog.accept()
        record = store.load(drive.identity)
        assert record is not None and record.frames == -47
        assert controller.settings.get("drive/writer/offset") == 0
    finally:
        close(qtbot, window)


def test_accepting_calibration_unchanged_does_not_copy_it_to_shared_preferences(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, _ = window_for(qtbot, tmp_path)
    controller = window.controller
    try:
        drive = controller.audio_drive
        assert isinstance(drive, HardwareDrive) and drive.identity is not None
        record = WriterOffset(
            identity=drive.identity,
            frames=-113,
            origin=WriterOffsetOrigin.CALIBRATED,
            test_id="ab" * 16,
            reader_identity=drive.identity,
            read_correction=6,
            measured_frames=119,
        )
        store = writer_offsets(controller)
        store.save(record)
        controller.execute("settings_drive")
        dialog = window.active_dialog
        assert isinstance(dialog, SettingsDialog)
        control = dialog.pages["Writer"].controls["offset"]
        assert isinstance(control, QSpinBox) and control.value() == -113
        dialog.accept()
        assert store.load(drive.identity) == record
        assert controller.settings.get("drive/writer/offset") == 0
        assert "drive/writer/offset" not in dialog.values()
    finally:
        close(qtbot, window)


@pytest.mark.parametrize("change", ["firmware", "replacement", "unidentified"])
@pytest.mark.parametrize("assigned_profile", [False, True])
def test_changed_recorder_never_reuses_unbound_profile_correction(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
    assigned_profile: bool,
) -> None:
    window, _ = window_for(qtbot, tmp_path)
    controller = window.controller
    writer = None
    try:
        workspace = controller.virtual_workspace
        assert workspace is not None
        original = workspace.backend.hardware_identity
        store = writer_offsets(controller)
        store.save(WriterOffset(identity=original, frames=-113))
        values = SettingsSnapshot({"drive/writer/offset": -113})
        profiles = (
            (DrivePreset("Old recorder", values, device_id=original.device_id),)
            if assigned_profile
            else ()
        )
        # Previously saved profiles remain valid files, but cannot identify firmware.
        controller.settings.replace(Profile("Old", values, drives=profiles))
        context = recording_context(controller)
        backend = VirtualWriter(tmp_path / "recorder", identifier=original.device_id)
        service = WritingService(
            backend, tmp_path / "jobs", backend.load, backend.reserve
        )
        writer = WritingWindow(service)
        qtbot.addWidget(writer)
        writer.corrections = context.corrections
        writer.show()
        writer.discover()
        qtbot.waitUntil(lambda: not writer.busy and writer.media is not None)
        assert writer.write_offset.value() == -113

        if change == "firmware":
            changed = replace(original, firmware="2")
        elif change == "replacement":
            changed = replace(original, model="Replacement recorder")
        else:
            changed = None
        monkeypatch.setattr(workspace.backend, "hardware_identity", changed)
        controller.audio_drive = workspace.hardware.load(
            original.device_id, CancellationToken()
        )
        writer.inspect()
        qtbot.waitUntil(lambda: not writer.busy)
        assert writer.write_offset.value() == 0, writer.status.text()
        assert writer.media is not None

        controller.execute("settings_drive")
        dialog = window.active_dialog
        assert isinstance(dialog, SettingsDialog)
        control = dialog.pages["Writer"].controls["offset"]
        assert isinstance(control, QSpinBox) and control.value() == 0
        assert control.isEnabled() == (changed is not None)
        dialog.accept()
        assert store.load(changed) is None
        writer.inspect()
        qtbot.waitUntil(lambda: not writer.busy)
        assert writer.write_offset.value() == 0

        source = tmp_path / "source.wav"
        wave_file(source, 300 * 588)
        writer.set_project(open_files((source,), CancellationToken()))
        writer.write.click()
        qtbot.waitUntil(lambda: not writer.busy, timeout=15000)
        result = writer.last_result
        assert result is not None and result.written
        assert result.verification_status == "Matched", writer.status.text()
    finally:
        if writer is not None:
            writer.reject()
            qtbot.waitUntil(lambda: not writer.busy)
        close(qtbot, window)


def test_settings_calibration_releases_modal_before_opening_document(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, _ = window_for(qtbot, tmp_path)
    try:
        window.controller.execute("settings_drive")
        dialog = window.active_dialog
        assert isinstance(dialog, SettingsDialog)
        button = dialog.findChild(QPushButton, "writer_calibration")
        assert button is not None and button.isEnabled()
        button.click()
        qtbot.waitUntil(lambda: bool(window.document_windows))
        calibration = window.document_windows[-1]
        assert isinstance(calibration, CalibrationWindow)
        assert not calibration.isModal()
        qtbot.waitUntil(lambda: not calibration.busy and calibration.media is not None)
        assert window.active_dialog is None
    finally:
        close(qtbot, window)
