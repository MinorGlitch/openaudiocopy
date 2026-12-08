from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtWidgets import QCheckBox, QMessageBox, QPushButton
from pytestqt.qtbot import QtBot
from support.playback_ui import close, window_for
from support.writing import wave_file

from openaudiocopy.application.writing.calibration import (
    is_offset_test_disc,
    read_offset_test,
)
from openaudiocopy.application.writing.project import open_files
from openaudiocopy.application.writing.service import WritingService
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.writing.offset_test_disc import MarkerSearch
from openaudiocopy.demo.writing import VirtualWriter
from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.devices.writing.offsets import WriterOffset, WriterOffsetOrigin
from openaudiocopy.ui.settings.dialog import SettingsDialog
from openaudiocopy.ui.workflows.recorders import (
    recording_context,
    writer_offsets,
)
from openaudiocopy.ui.writing.offset_test_cd import OffsetTestCdWriter
from openaudiocopy.ui.writing.window import WritingWindow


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
        control = dialog.writer_offset
        assert control is not None and control.isEnabled()
        assert control.value() == 113
        control.setValue(-47)
        dialog.accept()
        record = store.load(drive.identity)
        assert record is not None and record.frames == -47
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
            frames=113,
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
        control = dialog.writer_offset
        assert control is not None and control.value() == 113
        # The correction is saved per drive, not as a preference.
        assert "drive/writer/offset" not in dialog.values()
        dialog.accept()
        assert store.load(drive.identity) == record
    finally:
        close(qtbot, window)


@pytest.mark.parametrize("change", ["firmware", "replacement", "unidentified"])
def test_changed_recorder_never_reuses_another_drives_correction(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    window, _ = window_for(qtbot, tmp_path)
    controller = window.controller
    writer = None
    try:
        workspace = controller.virtual_workspace
        assert workspace is not None
        original = workspace.backend.hardware_identity
        device = workspace.backend.info.identifier
        store = writer_offsets(controller)
        store.save(WriterOffset(identity=original, frames=-113))
        context = recording_context(controller)
        backend = VirtualWriter(tmp_path / "recorder", identifier=device)
        service = WritingService(
            backend, tmp_path / "jobs", backend.load, backend.reserve
        )
        writer = WritingWindow(service)
        qtbot.addWidget(writer)
        writer.corrections = context.corrections
        writer.show()
        writer.discover()
        qtbot.waitUntil(lambda: not writer.busy and writer.media is not None)
        assert writer.write_options.offsets.write == -113

        if change == "firmware":
            changed = replace(original, firmware="2")
        elif change == "replacement":
            changed = replace(original, model="Replacement recorder")
        else:
            changed = None
        monkeypatch.setattr(workspace.backend, "hardware_identity", changed)
        controller.audio_drive = workspace.hardware.load(device, CancellationToken())
        writer.inspect()
        qtbot.waitUntil(lambda: not writer.busy)
        assert writer.write_options.offsets.write == 0, writer.status.text()
        assert writer.media is not None

        controller.execute("settings_drive")
        dialog = window.active_dialog
        assert isinstance(dialog, SettingsDialog)
        control = dialog.writer_offset
        assert control is not None and control.value() == 0
        assert control.isEnabled() == (changed is not None)
        dialog.accept()
        assert store.load(changed) is None
        writer.inspect()
        qtbot.waitUntil(lambda: not writer.busy)
        assert writer.write_options.offsets.write == 0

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


def test_create_offset_test_cd_writes_eacs_disc_with_the_typed_offset(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _ = window_for(qtbot, tmp_path)
    messages: list[str] = []
    # A failed write reports its error in a warning box; record it, so the test
    # shows the error instead of waiting behind an open box.
    for box in ("information", "warning"):
        monkeypatch.setattr(
            QMessageBox, box, lambda _parent, _title, text: messages.append(text)
        )
    questions: list[str] = []
    answer = QMessageBox.StandardButton.Cancel

    def question(*args: object) -> QMessageBox.StandardButton:
        questions.append(str(args[2]))
        return answer

    monkeypatch.setattr(QMessageBox, "question", question)
    try:
        window.controller.execute("settings_drive")
        dialog = window.active_dialog
        assert isinstance(dialog, SettingsDialog)
        spin_up = dialog.pages["Drive"].controls["spin_up"]
        assert isinstance(spin_up, QCheckBox)
        spin_up.setChecked(True)

        # As in EAC, the test CD uses the offset typed beside the button,
        # saved or not.
        assert dialog.writer_offset is not None
        dialog.writer_offset.setValue(30)
        button = dialog.findChild(QPushButton, "create_offset_test_cd")
        assert button is not None and button.text() == "Create Offset Test CD"

        # The burn is confirmed first; Cancel writes nothing.
        button.click()
        assert questions == [
            "Write EAC's offset test CD, about 29 minutes of noise, with a write "
            "offset of 30 samples?"
        ]
        assert not dialog.findChildren(OffsetTestCdWriter)

        answer = QMessageBox.StandardButton.Yes
        button.click()
        qtbot.waitUntil(lambda: bool(messages), timeout=60000)
        assert messages == ["The offset test CD has been written."]
        assert dialog.isVisible() and spin_up.isChecked()

        # The virtual writer and reader have no offsets of their own, so the
        # disc written with a write offset of +30 holds the audio 30 samples
        # early, and EAC's search finds -30.
        workspace = window.controller.virtual_workspace
        assert workspace is not None
        token = CancellationToken()
        recorder = workspace.writer.recorder.identifier
        workspace.writer.close_tray(recorder, token)
        recorded = workspace.writer.load(recorder, token)
        assert is_offset_test_disc(recorded.layout)
        search = read_offset_test(recorded, token)
        assert search == MarkerSearch(offset=-30, confirmed=True)

        dialog.accept()
        assert window.controller.drive_snapshot().get("drive/read/spin_up") is True
    finally:
        close(qtbot, window)
