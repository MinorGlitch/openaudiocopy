"""Import results contain native values and review notes, never legacy payloads."""

from dataclasses import dataclass
from enum import StrEnum

from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.preferences.model import SettingsSnapshot


class NoteKind(StrEnum):
    """What an import note asks of the user."""

    # Imported, but needs checking on this computer.
    REVIEW = "review"
    # Imported in a different form from EAC's.
    CHANGED = "changed"
    # Not imported.
    OMITTED = "omitted"


@dataclass(frozen=True, slots=True)
class ImportNote:
    # The EAC setting, or what the note is about.
    field: str
    message: str
    kind: NoteKind = NoteKind.OMITTED

    def __post_init__(self) -> None:
        object.__setattr__(self, "kind", NoteKind(self.kind))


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
