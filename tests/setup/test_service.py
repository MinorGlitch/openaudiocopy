"""Setup uses real service paths without physical hardware or public requests."""

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest
from setup_helpers import make_setup

from openaudiocopy.application.setup import SetupService
from openaudiocopy.application.setup.service import current_profile
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.demo.backend import DemoBackend
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.detection.model import (
    Choice,
    DetectionProgress,
    DriveDetection,
    DriveOptions,
    DriveRecord,
)
from openaudiocopy.devices.hardware.detection.run import detect
from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.devices.hardware.macos.backend import MacOSBackend
from openaudiocopy.devices.hardware.macos.ioctl import NativeCd
from openaudiocopy.devices.hardware.macos.registry import RegistryDrive
from openaudiocopy.devices.names import DriveNames, drive_key
from openaudiocopy.devices.offsets.model import DriveOffset, OffsetOrigin
from openaudiocopy.preferences import Preferences, Profile


@pytest.fixture
def service(tmp_path: Path) -> SetupService:
    settings = Preferences(tmp_path / "current.cfg")
    settings.update({"general/theme": "stock"})
    return make_setup(settings)


def finish(service: SetupService) -> Profile:
    return replace(
        service.original,
        settings=service.original.settings.with_changes(
            {"general/setup_completed": True}
        ),
    )


def test_lookup_and_names_are_staged_then_persisted(service: SetupService) -> None:
    cancel = CancellationToken()
    (item,) = service.discover(cancel)
    item = service.lookup(item, cancel, online=True)
    assert item.offset is not None and item.offset.frames is not None
    assert item.offset.origin == OffsetOrigin.PUBLISHED
    assert service.offsets.load(item.identity) is None
    assert not service.names.path.exists()
    service.apply(finish(service), (replace(item, name="Upper drive"),), cancel)
    assert service.offsets.load(item.identity) == item.offset
    assert DriveNames(service.names.path).name(item.listing) == "Upper drive"
    assert Preferences(service.settings.path).get("general/theme") == "stock"


def test_manual_offset_survives_published_lookup(service: SetupService) -> None:
    cancel = CancellationToken()
    (item,) = service.discover(cancel)
    assert item.identity is not None
    manual = DriveOffset(item.identity, frames=91, origin=OffsetOrigin.MANUAL)
    item = service.lookup(replace(item, offset=manual), cancel, online=True)
    assert item.offset is not None
    assert item.offset.frames == 91
    assert item.offset.origin == OffsetOrigin.MANUAL
    assert item.offset.published_frames is not None


def test_virtual_detection_uses_real_algorithm_and_preserves_manual_choices(
    service: SetupService, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = CancellationToken()
    (item,) = service.discover(token)
    now = 0.0

    def wait(seconds: float) -> None:
        nonlocal now
        now += seconds

    monkeypatch.setattr(token, "wait", wait)

    def run(
        drive: HardwareDrive,
        cancel: CancellationToken,
        *,
        progress: Callable[[DetectionProgress], None],
        restore_speed: int | None,
    ) -> DriveDetection:
        return detect(
            drive,
            cancel,
            clock=lambda: now,
            progress=progress,
            restore_speed=restore_speed,
        )

    monkeypatch.setattr("openaudiocopy.application.setup.service.detect", run)
    tested = service.detect(item, token, lambda _: None)
    assert tested.features is not None
    choices = DriveOptions(c2=Choice.OFF)
    tested = replace(tested, features=DriveRecord(tested.features.detection, choices))
    again = service.detect(tested, token, lambda _: None)
    assert again.features is not None and again.features.options == choices
    assert service.capabilities.load(item.identity) is None
    service.apply(finish(service), (again,), token)
    assert service.capabilities.load(item.identity) == again.features


def test_identification_is_targeted_and_refuses_active_session(
    service: SetupService,
) -> None:
    token = CancellationToken()
    (item,) = service.discover(token)
    backend = service.hardware.backend
    assert isinstance(backend, DemoBackend)
    drive = service.hardware.load(item.listing.info.identifier, token)
    with drive.open(drive.layout.media_id, cancel=token):
        with pytest.raises(DeviceError) as error:
            service.identify(item, token, opened=True)
        assert error.value.code == DeviceErrorCode.BUSY
    assert backend.tray_commands == []
    service.identify(item, token, opened=True)
    assert backend.tray_commands == ["eject"]
    assert backend.removed
    service.identify(item, token, opened=False)
    assert backend.tray_commands == ["eject", "close"]
    assert not backend.removed


def test_identical_models_have_separate_connection_names(service: SetupService) -> None:
    token = CancellationToken()
    (item,) = service.discover(token)
    second = replace(
        item,
        listing=replace(
            item.listing, info=replace(item.listing.info, identifier="virtual:second")
        ),
        identity=None,
        offset=None,
    )
    service.apply(
        finish(service),
        (replace(item, name="Upper"), replace(second, name="Lower")),
        token,
    )
    saved = DriveNames(service.names.path)
    assert saved.label(item.listing).startswith("Upper —")
    assert saved.label(second.listing).startswith("Lower —")
    assert drive_key(item.listing) != drive_key(second.listing)


def test_cancel_and_failed_save_leave_all_settings_untouched(
    service: SetupService, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openaudiocopy.preferences import commit

    token = CancellationToken()
    (item,) = service.discover(token)
    item = replace(service.lookup(item, token, online=True), name="Upper")
    token.cancel()
    with pytest.raises(JobCancelled):
        service.apply(finish(service), (item,), token)
    original_replace = commit.os.replace

    def fail_names(source: Path, target: Path) -> None:
        if target == service.names.path:
            raise OSError("Injected publication failure")
        original_replace(source, target)

    monkeypatch.setattr(commit.os, "replace", fail_names)
    with pytest.raises(OSError, match="Injected"):
        service.apply(finish(service), (item,), CancellationToken())
    assert current_profile(service.settings) == service.original
    assert not Preferences(service.settings.path).get("general/setup_completed")
    assert not service.names.path.exists()
    assert service.offsets.load(item.identity) is None


def test_changed_settings_are_not_overwritten(service: SetupService) -> None:
    token = CancellationToken()
    items = service.discover(token)
    service.settings.update({"general/theme": "native"})
    with pytest.raises(ValueError, match="Settings changed"):
        service.apply(finish(service), items, token)


def test_empty_macos_drive_identity_and_tray_need_no_toc(service: SetupService) -> None:
    empty = RegistryDrive("macos:91", "Reader", None, None, "1.0")
    commands = []

    def no_audio(_path: str) -> NativeCd:
        pytest.fail("Empty-drive setup opened an audio reader")

    backend = MacOSBackend(
        registry=lambda _: (empty,),
        opener=no_audio,
        tray_control=lambda drive, opened, _: commands.append(
            (drive.identifier, opened)
        ),
    )
    service.hardware = HardwareService(backend)
    token = CancellationToken()
    (item,) = service.discover(token)
    assert item.identity is not None and not item.listing.media_present
    service.identify(item, token, opened=True)
    assert commands == [("macos:91", True)]
    service.apply(finish(service), (replace(item, name="Desk drive"),), token)
    assert service.names.name(item.listing) == "Desk drive"


def test_mac_connection_names_do_not_follow_reused_ids_after_reboot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openaudiocopy.devices.hardware.macos import backend as module

    entry = RegistryDrive("macos:91", "Reader", None, None, "1.0")
    backend = MacOSBackend(registry=lambda _: (entry,))
    monkeypatch.setattr(module, "_boot_id", lambda: "first-boot")
    (first,) = backend.discover(CancellationToken())
    monkeypatch.setattr(module, "_boot_id", lambda: "second-boot")
    (second,) = backend.discover(CancellationToken())
    assert drive_key(first) != drive_key(second)


def test_external_profile_edit_before_discovery_is_preserved(
    service: SetupService,
) -> None:
    external = Preferences(service.settings.path)
    external.update({"general/theme": "native"})
    items = service.discover(CancellationToken())
    with pytest.raises(ValueError, match="Settings changed"):
        service.apply(finish(service), items, CancellationToken())
    assert Preferences(service.settings.path).get("general/theme") == "native"


def test_virtual_name_follows_drive_when_album_changes(service: SetupService) -> None:
    (item,) = service.discover(CancellationToken())
    other_album = replace(
        item.listing, info=replace(item.listing.info, name="Another album")
    )
    assert drive_key(item.listing) == drive_key(other_album)
