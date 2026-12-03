"""Drive-specific gap choices configure the real discovery workflow."""

from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtWidgets import QCheckBox, QComboBox, QMessageBox
from pytestqt.qtbot import QtBot
from support.native_harness import position_response

from openaudiocopy.application.layout import discover_drive_layout
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.layout.settings import GapAccuracy, GapMethod, GapSettings
from openaudiocopy.core.models.units import SectorAddress
from openaudiocopy.demo.backend import DemoBackend, DemoConnection
from openaudiocopy.demo.catalog import ALBUMS
from openaudiocopy.devices.hardware import mmc_position as mmc
from openaudiocopy.devices.hardware.capabilities import HardwareIdentity
from openaudiocopy.devices.hardware.gap_settings import GapRecord, GapSettingsStore
from openaudiocopy.devices.hardware.service import HardwareService
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.settings import SettingsDialog
from openaudiocopy.ui.settings.drive_sheet import DriveSheet


def test_store_keys_all_drive_firmware_and_transport_fields(tmp_path: Path) -> None:
    identity = HardwareIdentity("model", "firmware", "transport", "connection")
    store = GapSettingsStore(tmp_path)
    record = GapRecord(GapSettings(GapMethod.AUTO, GapAccuracy.SECURE), GapMethod.B)
    store.save(identity, record)
    assert store.load(identity) == record
    for field in ("model", "firmware", "transport", "connection"):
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
        drive=DriveSheet(
            gap_settings=selected,
            prepare_gap_settings=prepare,
        ),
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
        drive=DriveSheet(
            gap_settings=selected,
            prepare_gap_settings=prepare,
        ),
    )
    qtbot.addWidget(rejected)
    rejected.reject()
    assert len(saved) == 1


def test_method_c_keeps_collecting_when_reported_coordinates_exceed_command_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(mmc, "POSITION_POLL_SECONDS", 0)
    coordinates = iter((1050, 1051, 1052, 1053))
    calls = []

    def command(cdb: bytes, capacity: int, token: CancellationToken) -> bytes:
        token.check()
        calls.append(cdb[0])
        if not capacity:
            return b""
        absolute = next(coordinates, 1053)
        return position_response(absolute, status=0x13 if absolute == 1053 else 0x11)

    samples = mmc.position_samples(
        command, SectorAddress(900), SectorAddress(950), CancellationToken(), play=True
    )
    assert [position.absolute for position in samples[:4]] == [1050, 1051, 1052, 1053]
    assert all(position.absolute == 1053 for position in samples[4:])
    assert len(samples) == mmc.POSITION_POLLS
    assert calls == [0xA5, *([0x42] * mmc.POSITION_POLLS), 0x4E]


def test_play_decode_failure_still_stops_and_returns_no_partial_observations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(mmc, "POSITION_POLL_SECONDS", 0)
    reads = 0
    commands = []

    def command(cdb: bytes, capacity: int, cancel: CancellationToken) -> bytes:
        nonlocal reads
        commands.append(cdb[0])
        if not capacity:
            return b""
        reads += 1
        return position_response() if reads == 1 else b"bad"

    with pytest.raises(DeviceError) as caught:
        mmc.position_samples(
            command,
            SectorAddress(900),
            SectorAddress(950),
            CancellationToken(),
            play=True,
        )
    assert caught.value.code == DeviceErrorCode.INVALID_RESPONSE
    assert commands == [0xA5, 0x42, 0x42, 0x4E]


@pytest.mark.parametrize("play", [False, True])
def test_moving_position_media_change_invalidates_session_without_committing(
    monkeypatch: pytest.MonkeyPatch, play: bool
) -> None:
    backend = DemoBackend(ALBUMS[1])
    cancel = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, cancel)
    original = DemoConnection.position_samples

    def changed(
        self: DemoConnection,
        start: SectorAddress,
        end: SectorAddress,
        token: CancellationToken,
        *,
        play: bool,
    ) -> tuple:
        result = original(self, start, end, token, play=play)
        backend.snapshot = replace(backend.snapshot, generation="replacement-disc")
        return result

    monkeypatch.setattr(DemoConnection, "position_samples", changed)
    with drive.inspect(cancel) as session:
        with pytest.raises(DeviceError) as caught:
            session.read_position_samples(
                SectorAddress(50), SectorAddress(75), cancel, play=play
            )
        assert caught.value.code == DeviceErrorCode.MEDIA_CHANGED
        with pytest.raises(DeviceError) as caught:
            session.read_position_samples(
                SectorAddress(50), SectorAddress(75), cancel, play=play
            )
        assert caught.value.code == DeviceErrorCode.MEDIA_CHANGED
    assert not drive.layout.gaps_known


def test_cancelled_method_c_does_not_persist_a_preferred_method(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = DemoBackend(ALBUMS[1])
    cancel = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, cancel)
    assert drive.identity is not None
    store = GapSettingsStore(tmp_path / "gaps")
    saved = GapRecord(GapSettings(method=GapMethod.C))
    store.save(drive.identity, saved)
    original = DemoConnection.position_samples

    def cancelled(
        self: DemoConnection,
        start: SectorAddress,
        end: SectorAddress,
        token: CancellationToken,
        *,
        play: bool,
    ) -> tuple:
        result = original(self, start, end, token, play=play)
        token.cancel()
        return result

    monkeypatch.setattr(DemoConnection, "position_samples", cancelled)
    with pytest.raises(JobCancelled):
        discover_drive_layout(drive, cancel, store=store)
    assert store.load(drive.identity) == saved
    with drive.inspect(CancellationToken()):
        pass


def test_failed_gap_settings_save_does_not_apply_other_dialog_changes(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    preferences = Preferences(tmp_path / "current.cfg")
    preferences.reset()
    before = preferences.path.read_bytes() if preferences.path else b""
    errors = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: errors.append(args))

    def fail(_settings: GapSettings) -> tuple[Path, bytes]:
        raise OSError("Cannot write per-drive gap preferences")

    dialog = SettingsDialog(
        "drive",
        settings=preferences,
        drive=DriveSheet(
            gap_settings=GapSettings(),
            prepare_gap_settings=fail,
        ),
    )
    qtbot.addWidget(dialog)
    checkbox = dialog.pages["Extraction Method"].controls["c2_errors"]
    assert isinstance(checkbox, QCheckBox)
    checkbox.setChecked(True)
    dialog.accept()
    assert errors
    dialog.reject()
    assert preferences.get("drive/extraction/c2_errors") is False
    assert preferences.path and preferences.path.read_bytes() == before


def test_virtual_drive_gap_settings_do_not_touch_normal_drive_store(
    qtbot: QtBot, tmp_path: Path
) -> None:
    from PySide6.QtWidgets import QComboBox

    from openaudiocopy.core.layout.settings import GapAccuracy
    from openaudiocopy.devices.hardware.drive import HardwareDrive
    from openaudiocopy.ui.main_window import MainWindow

    preferences = Preferences(tmp_path / "current.cfg")
    window = MainWindow(settings=preferences)
    qtbot.addWidget(window)
    window.controller.load_virtual("quick")
    drive = window.controller.audio_drive
    workspace = window.controller.virtual_workspace
    assert isinstance(drive, HardwareDrive) and drive.identity is not None
    assert workspace is not None
    window.controller.execute("settings_drive")
    dialog = window.active_dialog
    assert isinstance(dialog, SettingsDialog)
    page = dialog.pages["Gap Detection"]
    method, accuracy = page.controls["method"], page.controls["accuracy"]
    assert isinstance(method, QComboBox) and isinstance(accuracy, QComboBox)
    method.setCurrentIndex(tuple(GapMethod).index(GapMethod.C))
    accuracy.setCurrentIndex(tuple(GapAccuracy).index(GapAccuracy.SECURE))
    dialog.accept()
    saved = window.controller._gap_store().load(drive.identity)
    assert saved == GapRecord(GapSettings(GapMethod.C, GapAccuracy.SECURE))
    assert preferences.get("drive/gaps/method") == "auto"
    assert not (tmp_path / "drive-gaps").exists()
    window.controller.clear_disc()
    assert window.controller._gap_store().load(drive.identity) is None


@pytest.mark.parametrize("existing_gap_file", [False, True])
def test_second_settings_replace_failure_restores_disk_and_memory(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    existing_gap_file: bool,
) -> None:
    import os

    from PySide6.QtWidgets import QComboBox

    from openaudiocopy.devices.hardware.capabilities import HardwareIdentity

    preferences = Preferences(tmp_path / "current.cfg")
    preferences.reset()
    assert preferences.path is not None
    before = preferences.path.read_bytes()
    identity = HardwareIdentity("model", "firmware", "transport", "test")
    store = GapSettingsStore(tmp_path / "gaps")
    previous = GapRecord(GapSettings(GapMethod.B))
    if existing_gap_file:
        store.save(identity, previous)
    gap_path, _ = store.prepare(identity, previous)
    gap_before = gap_path.read_bytes() if existing_gap_file else None
    errors = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: errors.append(args))
    replace_file = os.replace
    failed = False

    def fail_second(source: str | Path, destination: str | Path) -> None:
        nonlocal failed
        if Path(destination) == gap_path and not failed:
            failed = True
            raise OSError("Second settings destination unavailable")
        replace_file(source, destination)

    monkeypatch.setattr(os, "replace", fail_second)
    dialog = SettingsDialog(
        "drive",
        settings=preferences,
        drive=DriveSheet(
            gap_settings=previous.settings,
            prepare_gap_settings=lambda settings: store.prepare(
                identity, GapRecord(settings)
            ),
        ),
    )
    qtbot.addWidget(dialog)
    c2 = dialog.pages["Extraction Method"].controls["c2_errors"]
    method = dialog.pages["Gap Detection"].controls["method"]
    assert isinstance(c2, QCheckBox) and isinstance(method, QComboBox)
    c2.setChecked(True)
    method.setCurrentIndex(tuple(GapMethod).index(GapMethod.C))
    dialog.accept()
    assert failed and errors
    dialog.reject()
    assert preferences.get("drive/extraction/c2_errors") is False
    assert preferences.path.read_bytes() == before
    if gap_before is None:
        assert not gap_path.exists()
    else:
        assert gap_path.read_bytes() == gap_before
    assert not list(tmp_path.rglob(".settings-*"))


def test_successful_settings_apply_updates_both_files_without_revisions(
    qtbot: QtBot, tmp_path: Path
) -> None:
    from PySide6.QtWidgets import QComboBox

    from openaudiocopy.core.layout.settings import GapAccuracy
    from openaudiocopy.devices.hardware.capabilities import HardwareIdentity

    preferences = Preferences(tmp_path / "current.cfg")
    preferences.reset()
    identity = HardwareIdentity("model", "firmware", "transport", "test")
    store = GapSettingsStore(tmp_path / "gaps")
    previous = GapRecord(GapSettings(GapMethod.B))
    store.save(identity, previous)
    dialog = SettingsDialog(
        "drive",
        settings=preferences,
        drive=DriveSheet(
            gap_settings=previous.settings,
            prepare_gap_settings=lambda settings: store.prepare(
                identity, GapRecord(settings)
            ),
        ),
    )
    qtbot.addWidget(dialog)
    c2 = dialog.pages["Extraction Method"].controls["c2_errors"]
    method = dialog.pages["Gap Detection"].controls["method"]
    accuracy = dialog.pages["Gap Detection"].controls["accuracy"]
    assert isinstance(c2, QCheckBox)
    assert isinstance(method, QComboBox) and isinstance(accuracy, QComboBox)
    c2.setChecked(True)
    method.setCurrentIndex(tuple(GapMethod).index(GapMethod.C))
    accuracy.setCurrentIndex(tuple(GapAccuracy).index(GapAccuracy.SECURE))
    dialog.accept()
    assert preferences.get("drive/extraction/c2_errors") is True
    assert Preferences(preferences.path).get("drive/extraction/c2_errors") is True
    assert store.load(identity) == GapRecord(
        GapSettings(GapMethod.C, GapAccuracy.SECURE)
    )
    assert len([path for path in tmp_path.rglob("*") if path.is_file()]) == 2
    assert not list(tmp_path.rglob(".settings-*"))


def test_committed_settings_cleanup_error_keeps_memory_in_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    preferences = Preferences(tmp_path / "current.cfg")
    preferences.reset()
    assert preferences.path is not None
    before = preferences.path.read_bytes()
    unlink = Path.unlink

    def locked_original(path: Path, *, missing_ok: bool = False) -> None:
        if (
            path.name.startswith(".settings-")
            and path.exists()
            and path.read_bytes() == before
        ):
            raise PermissionError("Temporary settings rollback link is locked")
        unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", locked_original)
    preferences.update(
        {"drive/extraction/c2_errors": True},
        additional_files=((tmp_path / "drive.cfg", b"new gap settings"),),
    )
    assert preferences.get("drive/extraction/c2_errors") is True
    assert Preferences(preferences.path).get("drive/extraction/c2_errors") is True
    assert (tmp_path / "drive.cfg").read_bytes() == b"new gap settings"
