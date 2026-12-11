"""Beginner mode's changes to the drive records OAC has saved.

EAC resets the offset choices of every drive it knows when beginner mode is
turned on, and sets every write offset to 0. A drive whose read offset
AccurateRip configured keeps its offset choices.
"""

from dataclasses import dataclass
from pathlib import Path

from openaudiocopy.devices.drive_settings import DriveSettingsStore
from openaudiocopy.devices.hardware.capabilities import HardwareIdentity
from openaudiocopy.devices.offsets.model import OffsetOrigin
from openaudiocopy.devices.offsets.store import OffsetStore
from openaudiocopy.devices.writing.offsets import WriterOffset, WriterOffsetStore
from openaudiocopy.preferences.beginner import BEGINNER_DRIVE_VALUES
from openaudiocopy.preferences.model import SettingsSnapshot

from .drive_presets import preset_key

type Prepared = tuple[Path, bytes]

# Read offsets that came from AccurateRip: its drive offset list, its key
# discs, or one disc it knows.
FROM_ACCURATERIP = frozenset(
    {OffsetOrigin.PUBLISHED, OffsetOrigin.CALIBRATED, OffsetOrigin.DETECTED}
)


@dataclass(frozen=True, slots=True)
class DriveStores:
    """The records beginner mode changes, for the workspace in use."""

    settings: DriveSettingsStore
    offsets: OffsetStore
    writers: WriterOffsetStore


def beginner_drive_files(
    general: SettingsSnapshot, stores: DriveStores
) -> tuple[Prepared, ...]:
    """The drive records to save with the preferences that turn beginner mode on.

    `general` holds the preferences before the change. A drive without values
    of its own uses those, and the change resets them as well, so a drive
    that keeps its choices is given them as its own.
    """
    from_accuraterip = {
        record.identity
        for record in stores.offsets.saved()
        if record.origin in FROM_ACCURATERIP
    }
    own = dict(stores.settings.saved())
    files: list[Prepared] = []

    identities: set[HardwareIdentity] = own.keys() | from_accuraterip
    for identity in sorted(identities, key=preset_key):
        values = own.get(identity, {})
        if identity in from_accuraterip:
            kept = {
                key: values.get(key, general.get(key)) for key in BEGINNER_DRIVE_VALUES
            }
            changed = {**values, **kept}
        else:
            changed = {**values, **BEGINNER_DRIVE_VALUES}

        if changed != values:
            files.append(stores.settings.prepare(identity, changed))

    for record in stores.writers.saved():
        if record.frames:
            reset = WriterOffset(identity=record.identity, frames=0)
            files.append(stores.writers.prepare(reset))

    return tuple(files)
