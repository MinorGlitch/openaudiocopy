"""ReplayGain tags and safe playback gain, separate from saved audio processing."""

import math
import re
from dataclasses import dataclass

from openaudiocopy.core.models.encoding import AudioTags
from openaudiocopy.core.tagging.model import FieldEdit, TagEdit

from .model import GainMode, Loudness

FIELDS = (
    "REPLAYGAIN_TRACK_GAIN",
    "REPLAYGAIN_TRACK_PEAK",
    "REPLAYGAIN_ALBUM_GAIN",
    "REPLAYGAIN_ALBUM_PEAK",
    "REPLAYGAIN_REFERENCE_LOUDNESS",
    "R128_TRACK_GAIN",
    "R128_ALBUM_GAIN",
)


def remove_gain(tags: AudioTags) -> AudioTags:
    return removal().apply(tags)


def removal() -> TagEdit:
    return TagEdit(tuple(FieldEdit(name, ()) for name in FIELDS))


def gain_edit(track: Loudness, album: Loudness | None = None) -> TagEdit:
    values: dict[str, str] = {}
    for scope, measurement in (("TRACK", track), ("ALBUM", album)):
        if measurement is not None:
            gain = measurement.gain_db
            if gain is not None:
                values[f"REPLAYGAIN_{scope}_GAIN"] = f"{gain:+.2f} dB"
            values[f"REPLAYGAIN_{scope}_PEAK"] = f"{measurement.peak:.8f}"
    return TagEdit(
        tuple(
            FieldEdit(name, (values[name],) if name in values else ())
            for name in FIELDS
        )
    )


def r128_gain_edit(track: Loudness, album: Loudness | None = None) -> TagEdit:
    """RFC 7845 gains use Q7.8 integers relative to -23 LUFS and have no peak tag."""
    values = {}
    for scope, measurement in (("TRACK", track), ("ALBUM", album)):
        if measurement is None or measurement.gain_db is None:
            continue
        gain = round((measurement.gain_db - 5.0) * 256)
        if not -32768 <= gain <= 32767:
            raise ValueError("Measured loudness exceeds the Opus gain-tag range")
        values[f"R128_{scope}_GAIN"] = str(gain)
    return TagEdit(
        tuple(
            FieldEdit(name, (values[name],) if name in values else ())
            for name in FIELDS
        )
    )


@dataclass(frozen=True, slots=True)
class PlaybackGain:
    db: float = 0.0
    limited: bool = False
    available: bool = False

    @property
    def multiplier(self) -> float:
        return 10 ** (self.db / 20)


def playback_gain(tags: AudioTags, mode: GainMode) -> PlaybackGain:
    if mode == GainMode.OFF:
        return PlaybackGain()
    scope = mode.value.upper()
    gain = _number(tags, f"REPLAYGAIN_{scope}_GAIN", gain=True)
    peak = _number(tags, f"REPLAYGAIN_{scope}_PEAK", gain=False)
    if gain is None:
        r128 = [
            value for name, value in tags.values if name.upper() == f"R128_{scope}_GAIN"
        ]
        if len(r128) == 1 and re.fullmatch(r"[+-]?\d+", r128[0]):
            value = int(r128[0])
            if -32768 <= value <= 32767:
                # Match the application's -18 LUFS playback target. The
                # decoder already applies Opus's mandatory header gain.
                gain = value / 256 + 5.0
                peak = None
    if gain is None or not -120 <= gain <= 60:
        return PlaybackGain()

    # Without a usable peak, attenuation is safe but amplification is not.
    ceiling = 0.0 if peak is None or peak <= 0 else -20 * math.log10(peak)
    actual = min(gain, ceiling)
    return PlaybackGain(db=actual, limited=actual < gain, available=True)


def _number(tags: AudioTags, name: str, *, gain: bool) -> float | None:
    values = [value.strip() for key, value in tags.values if key.upper() == name]
    if len(values) != 1:
        return None
    pattern = (
        r"([+-]?(?:\d+(?:\.\d*)?|\.\d+))(?:\s*dB)?"
        if gain
        else r"(\d+(?:\.\d*)?|\.\d+)"
    )
    match = re.fullmatch(pattern, values[0], re.IGNORECASE)
    if match is None:
        return None
    value = float(match[1])
    return value if math.isfinite(value) else None
