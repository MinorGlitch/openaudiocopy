"""Drive presets in profiles: one drive's Drive Options, saved and given back.

As in EAC, a profile holds the Drive Options of the drive it was saved with,
and loading the profile gives that drive those values again. A drive's values
live in several records: its own Drive Options values, its read offset, its
gap settings and the feature choices kept with its detection. A preset carries
all of them as ordinary drive preferences, keyed by the drive's hardware
identity, so a profile can set up a drive that is not connected.
"""

import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from openaudiocopy.core.layout.settings import GapAccuracy, GapMethod, GapSettings
from openaudiocopy.devices.drive_settings import DriveSettingsStore, drive_values
from openaudiocopy.devices.hardware.capabilities import HardwareIdentity
from openaudiocopy.devices.hardware.detection.model import Outcome
from openaudiocopy.devices.hardware.detection.store import CapabilityStore
from openaudiocopy.devices.hardware.detection.strategy import (
    chosen_options,
    select_strategy,
)
from openaudiocopy.devices.hardware.gap_settings import GapRecord, GapSettingsStore
from openaudiocopy.devices.offsets.model import DriveOffset, OffsetOrigin
from openaudiocopy.devices.offsets.store import OffsetStore
from openaudiocopy.preferences.fields import SettingValue
from openaudiocopy.preferences.model import DrivePreset, SettingsSnapshot
from openaudiocopy.preferences.schema import FIELDS

type Prepared = tuple[Path, bytes]

READ_OFFSET = "drive/offset/read_samples"
GAP_METHOD = "drive/gaps/method"
GAP_ACCURACY = "drive/gaps/accuracy"
ACCURATE_STREAM = "drive/extraction/accurate_stream"
AUDIO_CACHE = "drive/extraction/audio_cache"
C2_ERRORS = "drive/extraction/c2_errors"


@dataclass(frozen=True, slots=True)
class DriveRecords:
    """The stores that together hold one drive's Drive Options."""

    settings: DriveSettingsStore
    offsets: OffsetStore
    gaps: GapSettingsStore
    capabilities: CapabilityStore


def preset_key(identity: HardwareIdentity) -> str:
    """The text a preset names its drive by."""
    return json.dumps(asdict(identity), sort_keys=True)


def preset_identity(key: str | None) -> HardwareIdentity | None:
    """The drive a preset belongs to; None for an unassigned or unknown one."""
    if key is None:
        return None
    try:
        values = json.loads(key)
        return HardwareIdentity(**values)
    except json.JSONDecodeError, TypeError, ValueError:
        return None


def drive_preset(
    name: str,
    identity: HardwareIdentity,
    general: SettingsSnapshot,
    records: DriveRecords,
) -> DrivePreset:
    """The drive's Drive Options as they apply now: its own over the general."""
    values: dict[str, SettingValue] = {
        key: general.get(key) for key in FIELDS if key.startswith("drive/")
    }
    values.update(records.settings.load(identity))

    offset = records.offsets.load(identity)
    if offset is not None and offset.frames is not None:
        values[READ_OFFSET] = offset.frames

    gaps = records.gaps.load(identity)
    if gaps is not None:
        values[GAP_METHOD] = gaps.settings.method.value
        values[GAP_ACCURACY] = gaps.settings.accuracy.value

    detection = records.capabilities.load(identity)
    if detection is not None:
        features = select_strategy(detection).secure
        values[ACCURATE_STREAM] = not features.align_reads
        values[AUDIO_CACHE] = features.bypass_cache
        values[C2_ERRORS] = features.use_c2

    return DrivePreset(name, SettingsSnapshot(values), preset_key(identity))


def preset_files(preset: DrivePreset, records: DriveRecords) -> list[Prepared]:
    """The drive's records with the preset's values, to be saved together."""
    identity = preset_identity(preset.device_id)
    if identity is None:
        return []
    values = preset.settings.values

    files: list[Prepared] = []
    own = drive_values(values)
    if own:
        saved = records.settings.load(identity)
        files.append(records.settings.prepare(identity, {**saved, **own}))

    if READ_OFFSET in values:
        files.extend(_read_offset(identity, int(values[READ_OFFSET]), records))

    if GAP_METHOD in values or GAP_ACCURACY in values:
        files.append(_gap_settings(identity, values, records))

    if any(key in values for key in (ACCURATE_STREAM, AUDIO_CACHE, C2_ERRORS)):
        files.extend(_feature_choices(identity, values, records))
    return files


def _read_offset(
    identity: HardwareIdentity, frames: int, records: DriveRecords
) -> list[Prepared]:
    saved = records.offsets.load(identity)
    if saved is not None and saved.frames == frames:
        # The same value keeps where it came from and its calibration discs.
        return []
    # A preset's offset becomes the drive's own, like an offset typed in
    # Drive Options.
    record = DriveOffset(identity=identity, frames=frames, origin=OffsetOrigin.MANUAL)
    return [records.offsets.prepare(record)]


def _gap_settings(
    identity: HardwareIdentity,
    values: Mapping[str, SettingValue],
    records: DriveRecords,
) -> Prepared:
    saved = records.gaps.load(identity)
    current = saved.settings if saved is not None else GapSettings()
    settings = GapSettings(
        GapMethod(str(values.get(GAP_METHOD, current.method.value))),
        GapAccuracy(str(values.get(GAP_ACCURACY, current.accuracy.value))),
    )
    preferred = saved.preferred if saved is not None else None
    return records.gaps.prepare(identity, GapRecord(settings, preferred))


def _feature_choices(
    identity: HardwareIdentity,
    values: Mapping[str, SettingValue],
    records: DriveRecords,
) -> list[Prepared]:
    # Feature choices are kept with the drive's detection. Without one, the
    # drive is detected before a secure rip, and only Accurate Stream is kept
    # among its own Drive Options values.
    detection = records.capabilities.load(identity)
    if detection is None:
        return []
    current = select_strategy(detection).secure
    returns_c2 = detection.detection.c2_support.outcome == Outcome.YES
    options = chosen_options(
        detection,
        accurate_stream=bool(values.get(ACCURATE_STREAM, not current.align_reads)),
        caches_audio=bool(values.get(AUDIO_CACHE, current.bypass_cache)),
        use_c2=returns_c2 and bool(values.get(C2_ERRORS, current.use_c2)),
    )
    return [records.capabilities.prepare(replace(detection, options=options))]
