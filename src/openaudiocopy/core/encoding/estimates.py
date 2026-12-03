"""The compressed size the track list shows before a track is copied.

Like EAC's Compr. Size column, this is an estimate from the output settings,
never the size of a written file: the track's length at the preset's bitrate.
"""

from openaudiocopy.core.models.encoding import (
    BitrateMode,
    CommandSettings,
    Mp3Settings,
    OpusSettings,
    OutputPreset,
    WaveSettings,
)

SECTOR_BYTES = 2352
SECTORS_PER_SECOND = 75

# LAME's published average bitrates of its VBR presets, -V 0 to -V 9.
LAME_VBR_KBPS = (245, 225, 190, 175, 165, 130, 115, 100, 85, 65)


def bitrate_kbps(preset: OutputPreset) -> int | None:
    """The average bitrate a preset writes; None when it has no set rate.

    Lossless formats follow the music, so they have none.
    """
    settings = preset.settings
    if isinstance(settings, Mp3Settings):
        if settings.mode == BitrateMode.VBR:
            return LAME_VBR_KBPS[settings.vbr_quality]
        return settings.bitrate_kbps
    if isinstance(settings, OpusSettings | CommandSettings):
        return settings.bitrate_kbps
    return None


def estimated_bytes(preset: OutputPreset, sectors: int) -> int | None:
    """A track's size in the preset's format; None when it cannot be told."""
    if isinstance(preset.settings, WaveSettings):
        return sectors * SECTOR_BYTES
    kbps = bitrate_kbps(preset)
    if kbps is None:
        return None
    return sectors * kbps * 1000 // (8 * SECTORS_PER_SECOND)
