"""Resolve the same drive settings for extraction and read-only audio analysis."""

from dataclasses import dataclass, replace

from openaudiocopy.core.devices import AudioDrive
from openaudiocopy.core.models.drive_speed import SpeedSettings
from openaudiocopy.core.models.read_policy import ReadPolicy
from openaudiocopy.core.models.recovery import ReadMode, RecoveryQuality, SecureSettings
from openaudiocopy.core.models.units import SampleFrameOffset
from openaudiocopy.core.offsets import OffsetMode
from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.devices.offsets.store import OffsetStore
from openaudiocopy.preferences.model import SettingsSource
from openaudiocopy.preferences.reading import read_speed

# Drive Options' Extraction Method choices.
MODES = {
    "burst": ReadMode.SEQUENTIAL,
    "fast": ReadMode.FAST,
    "secure": ReadMode.SECURE,
    "paranoid": ReadMode.PARANOID,
}


def paranoid_settings(quality: RecoveryQuality, disable_cache: bool) -> SecureSettings:
    """EAC's Paranoid mode: no C2, reads always lined up, block by block.

    Its cache choice is its own "Disable CD-ROM drive cache", not the
    detected features Secure mode uses.
    """
    return SecureSettings(
        quality=quality,
        align_reads=True,
        bypass_cache=disable_cache,
        use_c2=False,
        block_by_block=True,
    )


@dataclass(frozen=True, slots=True)
class ReadingSettings:
    mode: ReadMode
    correction: SampleFrameOffset
    secure: SecureSettings
    offset_description: str
    overread: bool = False
    speed: SpeedSettings = SpeedSettings()
    policy: ReadPolicy = ReadPolicy()


def reading_settings(
    preferences: SettingsSource,
    drive: AudioDrive,
    offsets: OffsetStore,
    *,
    cue_only: bool = False,
) -> ReadingSettings:
    mode = (
        ReadMode.SEQUENTIAL
        if cue_only
        else MODES[str(preferences.get("drive/extraction/mode"))]
    )

    offset_mode = OffsetMode(str(preferences.get("drive/offset/mode")))
    key = (
        "drive/offset/read_samples"
        if offset_mode == OffsetMode.READ
        else "drive/offset/combined_samples"
    )
    correction = SampleFrameOffset(int(preferences.get(key)))
    accurate_stream = bool(preferences.get("drive/extraction/accurate_stream"))
    secure = SecureSettings(
        quality=RecoveryQuality(str(preferences.get("extraction/recovery_quality"))),
        align_reads=not accurate_stream,
        bypass_cache=bool(preferences.get("drive/extraction/audio_cache")),
        # As in EAC, reading without accurate stream has no C2 mode.
        use_c2=accurate_stream and bool(preferences.get("drive/extraction/c2_errors")),
    )
    description = "Manual extraction setting"
    if isinstance(drive, HardwareDrive):
        if offset_mode == OffsetMode.COMBINED:
            # The combined read/write correction replaces the read offset; a
            # recorder set this way writes without a separate write offset
            # (see core.offsets).
            description = "Combined read/write offset for this drive"
        else:
            saved = offsets.load(drive.identity)
            correction = SampleFrameOffset(
                saved.frames if saved is not None and saved.frames is not None else 0
            )
            description = (
                saved.description
                if saved is not None
                else "Unconfigured drive; zero correction applied"
            )
        # Detected features are configured on the drive. Without detection
        # only the drive's own Accurate Stream choice applies: bypassing the
        # cache needs the cache size detection measures, and C2 is offered
        # only once detection has found that the drive returns it.
        features = drive.secure_settings or SecureSettings(
            align_reads=not accurate_stream, bypass_cache=False
        )
        secure = replace(features, quality=secure.quality)
    if mode == ReadMode.PARANOID:
        secure = paranoid_settings(
            secure.quality, bool(preferences.get("drive/extraction/disable_cache"))
        )

    return ReadingSettings(
        mode=mode,
        correction=correction,
        secure=secure,
        offset_description=description,
        overread=bool(preferences.get("drive/offset/overread")),
        speed=read_speed(preferences),
        policy=ReadPolicy(
            skip_errors=bool(preferences.get("extraction/skip_errors")),
            duration_multiplier=(
                int(preferences.get("extraction/duration_multiplier"))
                if preferences.get("extraction/limit_duration")
                else None
            ),
            cooling_interval_seconds=(
                60 * int(preferences.get("extraction/cool_interval"))
                if preferences.get("extraction/cool_drive")
                else 0
            ),
            cooling_duration_seconds=(
                60 * int(preferences.get("extraction/cool_duration"))
                if preferences.get("extraction/cool_drive")
                else 0
            ),
        ),
    )
