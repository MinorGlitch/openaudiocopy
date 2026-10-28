"""Import results contain native values and review notes, never legacy payloads."""

from dataclasses import dataclass

from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.preferences.model import SettingsSnapshot


@dataclass(frozen=True, slots=True)
class ImportNote:
    field: str
    message: str


@dataclass(frozen=True, slots=True)
class DriveCandidate:
    name: str
    settings: SettingsSnapshot
    possible_names: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ProfileImport:
    settings: SettingsSnapshot
    drives: tuple[DriveCandidate, ...]
    notes: tuple[ImportNote, ...]
    outputs: tuple[OutputPreset, ...] | None = None
