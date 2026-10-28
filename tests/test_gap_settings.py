"""Drive-specific gap choices configure the real discovery workflow."""

from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtWidgets import QComboBox
from pytestqt.qtbot import QtBot

from openaudiocopy.application.layout import discover_drive_layout
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.layout.settings import GapAccuracy, GapMethod, GapSettings
from openaudiocopy.demo.backend import DemoBackend
from openaudiocopy.demo.catalog import ALBUMS
from openaudiocopy.devices.hardware.capabilities import HardwareIdentity
from openaudiocopy.devices.hardware.gap_settings import GapRecord, GapSettingsStore
from openaudiocopy.devices.hardware.service import HardwareService
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.settings import SettingsDialog


def test_store_keys_all_drive_firmware_and_transport_fields(tmp_path: Path) -> None:
    identity = HardwareIdentity(
        "drive", "model", "firmware", "transport", "environment"
    )
    store = GapSettingsStore(tmp_path)
    record = GapRecord(GapSettings(GapMethod.AUTO, GapAccuracy.SECURE), GapMethod.B)
    store.save(identity, record)
    assert store.load(identity) == record
    for field in ("device_id", "model", "firmware", "transport", "environment"):
        assert store.load(replace(identity, **{field: "changed"})) is None
    assert store.load(None) is None
    assert len(list(tmp_path.glob("*.cfg"))) == 1
    assert len(list(tmp_path.iterdir())) == 1


@pytest.mark.parametrize("method", (GapMethod.A, GapMethod.B, GapMethod.C))
@pytest.mark.parametrize("accuracy", tuple(GapAccuracy))
def test_saved_override_reaches_virtual_hardware_and_records_success(
    tmp_path: Path, method: GapMethod, accuracy: GapAccuracy
) -> None:
    backend = DemoBackend(ALBUMS[1])
    drive = HardwareService(backend).load(backend.info.identifier, CancellationToken())
    assert drive.identity is not None
    store = GapSettingsStore(tmp_path)
    store.save(drive.identity, GapRecord(GapSettings(method, accuracy)))
    result = discover_drive_layout(drive, CancellationToken(), store=store)
    assert result.complete, result.issues
    assert result.layout.tracks == backend.layout.tracks
    assert result.method == method.value
    assert store.load(drive.identity) == GapRecord(
        GapSettings(method, accuracy), method
    )
    assert not drive.layout.gaps_known


def test_drive_options_apply_and_cancel_preserve_profile_defaults(
    qtbot: QtBot, tmp_path: Path
) -> None:
    preferences = Preferences(tmp_path / "current.cfg")
    saved = []

    def prepare(settings: GapSettings) -> tuple[Path, bytes]:
        saved.append(settings)
        return tmp_path / "drive-gap.cfg", b"prepared"

    selected = GapSettings(GapMethod.B, GapAccuracy.SECURE)
    dialog = SettingsDialog(
        "drive",
        settings=preferences,
        gap_settings=selected,
        prepare_gap_settings=prepare,
    )
    qtbot.addWidget(dialog)
    page = dialog.pages["Gap Detection"]
    method, accuracy = page.controls["method"], page.controls["accuracy"]
    assert isinstance(method, QComboBox) and isinstance(accuracy, QComboBox)
    assert (method.currentIndex(), accuracy.currentIndex()) == (2, 2)
    assert not method.property("unimplemented")
    method.setCurrentIndex(3)
    dialog.accept()
    assert saved == [GapSettings(GapMethod.C, GapAccuracy.SECURE)]
    assert preferences.get("drive/gaps/method") == "auto"
    rejected = SettingsDialog(
        "drive",
        settings=preferences,
        gap_settings=selected,
        prepare_gap_settings=prepare,
    )
    qtbot.addWidget(rejected)
    rejected.reject()
    assert len(saved) == 1
