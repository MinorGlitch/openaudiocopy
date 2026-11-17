"""Staged setup using the ordinary device, detection and settings services."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from openaudiocopy.application.offsets import lookup_offset
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.capabilities import HardwareIdentity
from openaudiocopy.devices.hardware.detection.model import (
    DetectionProgress,
    DriveOptions,
    DriveRecord,
)
from openaudiocopy.devices.hardware.detection.run import detect
from openaudiocopy.devices.hardware.detection.store import CapabilityStore
from openaudiocopy.devices.hardware.detection.store import encode as encode_features
from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.devices.hardware.interfaces import DeviceListing
from openaudiocopy.devices.names import DriveNames, drive_key, validate_name
from openaudiocopy.devices.offsets.model import DriveOffset
from openaudiocopy.devices.offsets.store import OffsetStore
from openaudiocopy.devices.offsets.store import encode as encode_offset
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.preferences import Preferences, Profile
from openaudiocopy.preferences.cfg import encode_profile, load_profile
from openaudiocopy.preferences.reading import read_speed


@dataclass(frozen=True, slots=True)
class SetupDrive:
    listing: DeviceListing
    identity: HardwareIdentity | None = None
    features: DriveRecord | None = None
    offset: DriveOffset | None = None
    name: str = ""
    detail: str = ""


def current_profile(settings: Preferences) -> Profile:
    return Profile(
        "Current", settings.snapshot, settings.drives, settings.output_presets
    )


class SetupService:
    def __init__(
        self,
        settings: Preferences,
        hardware: HardwareService,
        capabilities: CapabilityStore,
        offsets: OffsetStore,
        provider: AccurateRipProvider,
        names: DriveNames,
        *,
        prepare_drive: Callable[[HardwareDrive], HardwareDrive] = lambda drive: drive,
    ) -> None:
        self.settings = settings
        self.hardware = hardware
        self.capabilities = capabilities
        self.offsets = offsets
        self.provider = provider
        self.names = names
        self.prepare_drive = prepare_drive
        self.original = current_profile(settings)
        self._profile_was_saved = settings.path is not None and settings.path.exists()
        self.original_names = dict(names.values)
        self._original_files: dict[Path, bytes | None] = {}

    @staticmethod
    def _read(path: Path) -> bytes | None:
        try:
            with path.open("rb") as source:
                data = source.read(4 * 1024 * 1024 + 1)
            if len(data) > 4 * 1024 * 1024:
                raise ValueError("Setup settings file exceeds the size limit")
            return data
        except FileNotFoundError:
            return None

    def _remember(self, path: Path) -> None:
        self._original_files.setdefault(path, self._read(path))

    def discover(self, cancel: CancellationToken) -> tuple[SetupDrive, ...]:
        self._remember(self.names.path)
        if self.settings.path is not None:
            self._remember(self.settings.path)
        result = []
        for listing in self.hardware.discover(cancel):
            identity = None
            detail = listing.unavailable_reason
            try:
                identity = self.hardware.identity(listing.info.identifier, cancel)
            except DeviceError as error:
                detail = str(error)
            if identity is not None:
                self._remember(self.capabilities.path(identity))
                self._remember(self.offsets.path(identity))
            result.append(
                SetupDrive(
                    listing=listing,
                    identity=identity,
                    features=self.capabilities.load(identity),
                    offset=self.offsets.load(identity),
                    name=self.names.name(listing),
                    detail=detail,
                )
            )
        cancel.check()
        return tuple(result)

    def detect(
        self,
        item: SetupDrive,
        cancel: CancellationToken,
        progress: Callable[[DetectionProgress], None],
    ) -> SetupDrive:
        drive = self.prepare_drive(
            self.hardware.load(item.listing.info.identifier, cancel)
        )
        if drive.identity is None:
            raise ValueError(
                "This drive does not report the identity needed to save tests"
            )
        if item.identity is not None and item.identity != drive.identity:
            raise ValueError("Drive changed; refresh the drive list")
        self._remember(self.capabilities.path(drive.identity))
        self._remember(self.offsets.path(drive.identity))
        previous = item.features or self.capabilities.load(drive.identity)
        result = detect(
            drive,
            cancel,
            progress=progress,
            restore_speed=read_speed(self.settings).requested_kbps,
        )
        record = DriveRecord(
            result,
            previous.options if previous is not None else DriveOptions(),
        )
        return replace(
            item,
            identity=drive.identity,
            features=record,
            offset=item.offset or self.offsets.load(drive.identity),
            detail="Drive tests finished. Review the results before saving.",
        )

    def lookup(
        self,
        item: SetupDrive,
        cancel: CancellationToken,
        *,
        online: bool,
    ) -> SetupDrive:
        if item.identity is None:
            raise ValueError(
                "Refresh the drive list to read its model and firmware first"
            )
        record = item.offset or DriveOffset(item.identity)
        # Virtual requests use the supplied closed transport, just like extraction.
        mode = FetchMode.ONLINE if online else FetchMode.OFFLINE
        update = lookup_offset(record, self.provider, cancel, mode)
        return replace(item, offset=update.record, detail=update.detail)

    def identify(
        self, item: SetupDrive, cancel: CancellationToken, *, opened: bool
    ) -> None:
        # Rediscovery protects against a disconnected/replaced entry. The hardware
        # service also refuses movement while a reading session owns this drive.
        current = next(
            (
                device
                for device in self.hardware.discover(cancel)
                if device.info.identifier == item.listing.info.identifier
            ),
            None,
        )
        if current is None or drive_key(current) != drive_key(item.listing):
            raise ValueError("Drive changed; refresh the drive list")
        if opened:
            self.hardware.eject(current.info.identifier, cancel)
        else:
            self.hardware.close_tray(current.info.identifier, cancel)

    def apply(
        self,
        profile: Profile,
        drives: tuple[SetupDrive, ...],
        cancel: CancellationToken,
    ) -> None:
        changed = current_profile(self.settings) != self.original
        if self.settings.path is not None:
            try:
                saved = replace(load_profile(self.settings.path), name="Current")
                changed |= encode_profile(saved) != encode_profile(self.original)
            except FileNotFoundError:
                changed |= self._profile_was_saved
        changed |= self.names.read() != self.original_names
        if changed:
            raise ValueError(
                "Settings changed while setup was open. Reopen the wizard."
            )

        files: dict[Path, bytes] = {}
        names = dict(self.original_names)
        for item in drives:
            key = drive_key(item.listing)
            name = validate_name(item.name)
            if name:
                names[key] = name
            else:
                names.pop(key, None)
            if item.features is not None:
                if (
                    item.features.detection.identity != item.identity
                    or item.identity is None
                ):
                    raise ValueError("Drive tests belong to another drive")
                files[self.capabilities.path(item.identity)] = encode_features(
                    item.features
                )
            if item.offset is not None:
                if item.offset.identity != item.identity:
                    raise ValueError("Offset belongs to another drive")
                files[self.offsets.path(item.offset.identity)] = encode_offset(
                    item.offset
                )
        if names != self.original_names:
            files[self.names.path] = DriveNames.encode(names)

        for path, previous in self._original_files.items():
            if self._read(path) != previous:
                raise ValueError(
                    "Saved settings changed during setup. Reopen the wizard."
                )
        cancel.check()
        # The existing grouped writer rolls back all replacements on failure.
        # Once publication starts, late cancellation must not report a false failure.
        self.settings.replace(profile, additional_files=tuple(files.items()))
        self.names.values = names
