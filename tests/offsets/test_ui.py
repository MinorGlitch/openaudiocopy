from dataclasses import replace
from pathlib import Path

from PySide6.QtWidgets import QDialogButtonBox, QSpinBox
from pytestqt.qtbot import QtBot
from support.accuraterip_service import offset_bytes, provider
from support.http import ScriptedTransport
from support.scripted_drive import CachedBackend

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.offsets.model import DriveOffset, OffsetOrigin
from openaudiocopy.devices.offsets.store import OffsetStore
from openaudiocopy.external.http import Response
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.settings import SettingsDialog
from openaudiocopy.ui.workflows.drive_offset import DriveOffsetDialog


def test_lookup_is_staged_and_saved_by_identity(qtbot: QtBot, tmp_path: Path) -> None:
    backend = CachedBackend()
    drive = HardwareService(backend).load(backend.info.identifier, CancellationToken())
    assert drive.identity is not None
    transport = ScriptedTransport(Response(200, offset_bytes(6, drive.identity.model)))
    store = OffsetStore(tmp_path / "offsets")
    dialog = DriveOffsetDialog(drive, store, provider(tmp_path, transport))
    qtbot.addWidget(dialog)
    dialog.show()
    assert not dialog.advanced.isVisible()
    dialog.options_button.click()
    assert dialog.manual.isVisible() and dialog.offline.isVisible()
    dialog.options_button.click()
    dialog.lookup_button.click()
    qtbot.waitUntil(lambda: not dialog.busy)
    assert dialog.record is not None and dialog.record.frames == 6
    assert dialog.published.text() == "+6 samples"
    assert store.load(drive.identity) is None
    assert dialog.buttons.button(QDialogButtonBox.StandardButton.Save).isEnabled()
    dialog.save()
    saved = store.load(drive.identity)
    assert saved is not None and saved.frames == 6
    assert saved.origin == OffsetOrigin.PUBLISHED
    assert store.load(replace(drive.identity, firmware="new")) is None


def test_manual_cancel_preserves_saved_offset(qtbot: QtBot, tmp_path: Path) -> None:
    backend = CachedBackend()
    drive = HardwareService(backend).load(backend.info.identifier, CancellationToken())
    assert drive.identity is not None
    store = OffsetStore(tmp_path / "offsets")
    original = DriveOffset(drive.identity, 6, OffsetOrigin.MANUAL)
    store.save(original)
    dialog = DriveOffsetDialog(
        drive, store, provider(tmp_path, ScriptedTransport(Response(404, b"")))
    )
    qtbot.addWidget(dialog)
    dialog.manual.setValue(12)
    dialog.use_manual()
    dialog.reject()
    assert store.load(drive.identity) == original


def test_saved_hardware_offset_overrides_profile_in_plan(
    qtbot: QtBot, tmp_path: Path
) -> None:
    backend = CachedBackend()
    drive = HardwareService(backend).load(backend.info.identifier, CancellationToken())
    assert drive.identity is not None
    preferences = Preferences(tmp_path / "current.cfg")
    preferences.update(
        {"drive/extraction/mode": "burst", "drive/offset/read_samples": 99}
    )
    window = MainWindow(settings=preferences, library_path=tmp_path / "library.sqlite3")
    qtbot.addWidget(window)
    window.controller.drive_offsets.save(
        DriveOffset(drive.identity, -6, OffsetOrigin.MANUAL)
    )
    window.controller.load_drive(drive)
    extraction = window.controller.start_extraction(tmp_path)
    assert extraction.plan.settings.read_offset_frames == -6
    assert "manual" in extraction.plan.settings.offset_description
    assert extraction.context.mode == FetchMode.ONLINE
    extraction.reject()
    settings = SettingsDialog(
        "drive", settings=preferences, hardware_offset=lambda: None, offset_frames=-6
    )
    qtbot.addWidget(settings)
    control = settings.pages["Offset / Speed"].controls["read_samples"]
    assert isinstance(control, QSpinBox)
    assert control.value() == -6 and not control.isEnabled()
    settings.accept()
    assert preferences.get("drive/offset/read_samples") == 99
