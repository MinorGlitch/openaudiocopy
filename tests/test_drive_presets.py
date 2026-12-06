"""A profile gives the drive it was saved with its Drive Options back, as in EAC."""

from pathlib import Path

from pytestqt.qtbot import QtBot
from support.playback_ui import close, window_for

from openaudiocopy.application.drive_presets import (
    DriveRecords,
    drive_preset,
    preset_files,
    preset_identity,
    preset_key,
)
from openaudiocopy.core.layout.settings import GapAccuracy, GapMethod, GapSettings
from openaudiocopy.devices.drive_settings import DriveSettingsStore
from openaudiocopy.devices.hardware.capabilities import HardwareIdentity
from openaudiocopy.devices.hardware.detection.store import CapabilityStore
from openaudiocopy.devices.hardware.gap_settings import GapRecord, GapSettingsStore
from openaudiocopy.devices.offsets.model import DriveOffset, OffsetOrigin
from openaudiocopy.devices.offsets.store import OffsetStore
from openaudiocopy.preferences import DrivePreset, Preferences, SettingsSnapshot
from openaudiocopy.preferences.commit import save_group

IDENTITY = HardwareIdentity("Example drive", "1.00", "usb", "1234:5678")


def records(root: Path) -> DriveRecords:
    return DriveRecords(
        settings=DriveSettingsStore(root / "drive-settings"),
        offsets=OffsetStore(root / "drive-offsets"),
        gaps=GapSettingsStore(root / "drive-gaps"),
        capabilities=CapabilityStore(root / "drive-capabilities"),
    )


def test_a_preset_carries_every_record_of_its_drive(tmp_path: Path) -> None:
    stores = records(tmp_path)
    stores.settings.save(IDENTITY, {"drive/extraction/mode": "paranoid"})
    save_group(
        (
            stores.offsets.prepare(
                DriveOffset(identity=IDENTITY, frames=6, origin=OffsetOrigin.MANUAL)
            ),
            stores.gaps.prepare(
                IDENTITY,
                GapRecord(GapSettings(GapMethod.B, GapAccuracy.SECURE)),
            ),
        )
    )
    general = Preferences().snapshot.with_changes({"drive/read/spin_up": True})

    preset = drive_preset("Example drive", IDENTITY, general, stores)
    assert preset_identity(preset.device_id) == IDENTITY
    values = preset.settings.values
    assert values["drive/extraction/mode"] == "paranoid"
    assert values["drive/read/spin_up"] is True
    assert values["drive/offset/read_samples"] == 6
    assert values["drive/gaps/method"] == "b"
    assert values["drive/gaps/accuracy"] == "secure"

    # Another computer, or the same one after the drive was set up again.
    other = records(tmp_path / "other")
    save_group(tuple(preset_files(preset, other)))
    assert other.settings.load(IDENTITY)["drive/extraction/mode"] == "paranoid"
    offset = other.offsets.load(IDENTITY)
    assert offset is not None and offset.frames == 6
    gaps = other.gaps.load(IDENTITY)
    assert gaps is not None
    assert gaps.settings == GapSettings(GapMethod.B, GapAccuracy.SECURE)


def test_a_preset_keeps_an_offset_it_agrees_with(tmp_path: Path) -> None:
    stores = records(tmp_path)
    looked_up = DriveOffset(
        identity=IDENTITY,
        frames=6,
        origin=OffsetOrigin.PUBLISHED,
        published_frames=6,
        published_sha256="a" * 64,
    )
    save_group((stores.offsets.prepare(looked_up),))
    preset = DrivePreset(
        "Example drive",
        SettingsSnapshot({"drive/offset/read_samples": 6}),
        preset_key(IDENTITY),
    )
    assert preset_files(preset, stores) == []

    changed = DrivePreset(
        "Example drive",
        SettingsSnapshot({"drive/offset/read_samples": 30}),
        preset_key(IDENTITY),
    )
    save_group(tuple(preset_files(changed, stores)))
    saved = stores.offsets.load(IDENTITY)
    assert saved is not None
    assert (saved.frames, saved.origin) == (30, OffsetOrigin.MANUAL)


def test_an_unassigned_preset_changes_no_drive(tmp_path: Path) -> None:
    stores = records(tmp_path)
    for device in (None, "/dev/sr0"):
        preset = DrivePreset(
            "Imported drive",
            SettingsSnapshot({"drive/read/spin_up": True}),
            device,
        )
        assert preset_files(preset, stores) == []


def test_loading_a_profile_gives_the_drive_its_saved_options(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, _ = window_for(qtbot, tmp_path)
    controller = window.controller
    try:
        identity = controller.drive_identity
        assert identity is not None
        controller.drive_settings.save(identity, {"drive/extraction/mode": "fast"})

        controller._store_profile("Fast drive")
        assert "Fast drive" in controller.profiles.names()

        # The drive is set up differently, then the profile is loaded again.
        controller.drive_settings.save(identity, {"drive/extraction/mode": "burst"})
        selector = window.profiles.selector
        selector.setCurrentIndex(selector.findText("Fast drive"))
        controller.execute("load_profile")

        own = controller.drive_settings.load(identity)
        assert own["drive/extraction/mode"] == "fast"
        assert controller.drive_snapshot().get("drive/extraction/mode") == "fast"
    finally:
        close(qtbot, window)
