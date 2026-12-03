"""Validated settings snapshots; changes become visible only after a successful save."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

from openaudiocopy.core.models.encoding import OutputPreset, validate_presets

from .fields import SettingValue
from .schema import FIELDS


@dataclass(frozen=True, slots=True)
class SettingsSnapshot:
    values: Mapping[str, SettingValue] = field(default_factory=dict)

    def __post_init__(self) -> None:
        checked: dict[str, SettingValue] = {}

        for key, value in self.values.items():
            if key not in FIELDS:
                raise ValueError(f"Unknown preference: {key}")

            checked[key] = FIELDS[key].validate(key, value)

        object.__setattr__(self, "values", MappingProxyType(checked))

    def get(self, key: str) -> SettingValue:
        return self.values.get(key, FIELDS[key].default)

    def with_changes(self, changes: Mapping[str, SettingValue]) -> SettingsSnapshot:
        return SettingsSnapshot({**self.values, **changes})

    def resolved(self) -> dict[str, SettingValue]:
        return {key: self.get(key) for key in FIELDS}


@dataclass(frozen=True, slots=True)
class DrivePreset:
    name: str
    settings: SettingsSnapshot
    device_id: str | None = None

    def __post_init__(self) -> None:
        if not self.name.strip() or len(self.name) > 256 or "\0" in self.name:
            raise ValueError("Drive preset needs a valid name")

        if any(not key.startswith("drive/") for key in self.settings.values):
            raise ValueError("Drive presets may contain only drive preferences")

        if self.device_id is not None and (
            not self.device_id or len(self.device_id) > 512
        ):
            raise ValueError("Invalid assigned device identity")


# Something settings can be read from: saved preferences, or a snapshot such
# as one drive's values over the general ones.
type SettingsSource = Preferences | SettingsSnapshot


@dataclass(frozen=True, slots=True)
class Profile:
    name: str
    settings: SettingsSnapshot = field(default_factory=SettingsSnapshot)
    drives: tuple[DrivePreset, ...] = ()
    outputs: tuple[OutputPreset, ...] = (OutputPreset(),)

    def __post_init__(self) -> None:
        validate_presets(self.outputs)
        if not self.name.strip() or len(self.name) > 128 or "\0" in self.name:
            raise ValueError("Profile needs a valid name")

        if len(self.drives) > 32:
            raise ValueError("A profile may contain at most 32 drive presets")


class Preferences:
    """Current native settings. In-memory instances are useful for dialogs and tests."""

    def __init__(self, path: Path | None = None) -> None:
        from .cfg import load_profile

        self.path = path
        self._profile = (
            load_profile(path)
            if path is not None and path.exists()
            else Profile("Current")
        )

    @property
    def snapshot(self) -> SettingsSnapshot:
        return self._profile.settings

    @property
    def drives(self) -> tuple[DrivePreset, ...]:
        return self._profile.drives

    @property
    def output_presets(self) -> tuple[OutputPreset, ...]:
        return self._profile.outputs

    def get(self, key: str) -> SettingValue:
        return self.snapshot.get(key)

    def update(
        self,
        changes: Mapping[str, SettingValue],
        *,
        outputs: tuple[OutputPreset, ...] | None = None,
        additional_files: tuple[tuple[Path, bytes], ...] = (),
    ) -> None:
        self.replace(
            Profile(
                "Current",
                self.snapshot.with_changes(changes),
                self.drives,
                outputs if outputs is not None else self.output_presets,
            ),
            additional_files=additional_files,
        )

    def replace(
        self,
        profile: Profile,
        *,
        additional_files: tuple[tuple[Path, bytes], ...] = (),
    ) -> None:
        from .cfg import encode_profile, save_profile
        from .commit import save_group

        current = Profile("Current", profile.settings, profile.drives, profile.outputs)

        if additional_files:
            files = additional_files
            if self.path is not None:
                files = ((self.path, encode_profile(current)), *files)
            save_group(files)
        elif self.path is not None:
            save_profile(self.path, current)

        self._profile = current

    def reset(self) -> None:
        self.replace(Profile("Current"))
