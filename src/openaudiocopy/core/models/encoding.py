"""Native codec settings and immutable metadata, independent of executables and UI."""

import re
from dataclasses import dataclass, field
from enum import StrEnum

from openaudiocopy.core.loudness.model import GainMode
from openaudiocopy.core.models.formats import format_for_codec


class BitrateMode(StrEnum):
    CBR = "cbr"
    ABR = "abr"
    VBR = "vbr"


@dataclass(frozen=True, slots=True)
class WaveSettings:
    """Uncompressed CD-quality PCM output, without embedded metadata."""


@dataclass(frozen=True, slots=True)
class AlacSettings:
    """Lossless Apple audio in an M4A container."""


class OpusMode(StrEnum):
    VBR = "vbr"
    CONSTRAINED = "constrained"
    CBR = "cbr"


@dataclass(frozen=True, slots=True)
class OpusSettings:
    bitrate_kbps: int = 160
    mode: OpusMode = OpusMode.VBR
    complexity: int = 10

    def __post_init__(self) -> None:
        if type(self.bitrate_kbps) is not int or not 6 <= self.bitrate_kbps <= 510:
            raise ValueError("Opus bitrate must be between 6 and 510 kbps")
        if not isinstance(self.mode, OpusMode):
            raise ValueError("Unknown Opus bitrate mode")
        if type(self.complexity) is not int or not 0 <= self.complexity <= 10:
            raise ValueError("Opus complexity must be between 0 and 10")


@dataclass(frozen=True, slots=True)
class FlacSettings:
    compression: int = 5

    def __post_init__(self) -> None:
        if type(self.compression) is not int or not 0 <= self.compression <= 8:
            raise ValueError("FLAC compression must be an integer from 0 to 8")


@dataclass(frozen=True, slots=True)
class Mp3Settings:
    mode: BitrateMode = BitrateMode.VBR
    bitrate_kbps: int = 192
    vbr_quality: int = 2

    def __post_init__(self) -> None:
        if not isinstance(self.mode, BitrateMode):
            raise ValueError("Unknown MP3 bitrate mode")
        if type(self.bitrate_kbps) is not int or self.bitrate_kbps not in (
            32,
            40,
            48,
            56,
            64,
            80,
            96,
            112,
            128,
            160,
            192,
            224,
            256,
            320,
        ):
            raise ValueError("Unsupported MP3 bitrate")
        if self.mode == BitrateMode.CBR and self.bitrate_kbps < 64:
            raise ValueError("LAME CBR needs at least 64 kbps to retain gapless timing")
        if type(self.vbr_quality) is not int or not 0 <= self.vbr_quality <= 9:
            raise ValueError("MP3 VBR quality must be between 0 and 9")


@dataclass(frozen=True, slots=True)
class OutputPreset:
    identifier: str = "flac"
    name: str = "FLAC"
    settings: (
        FlacSettings | Mp3Settings | WaveSettings | AlacSettings | OpusSettings
    ) = field(default_factory=FlacSettings)
    enabled: bool = True
    executable: str = ""
    write_tags: bool = True
    embed_cover: bool = True
    replay_gain: GainMode = GainMode.OFF
    deemphasis: bool = False
    # The folder template of an additional preset, relative to the chosen
    # output folder, like EAC's "Additional Filename" scheme. None writes its
    # files in the album folder. The first preset always writes there.
    folder: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.replay_gain, GainMode):
            raise ValueError("Unknown ReplayGain scan mode")
        if self.replay_gain != GainMode.OFF and (
            isinstance(self.settings, WaveSettings) or not self.write_tags
        ):
            raise ValueError(
                "ReplayGain output needs a tagged format with tags enabled"
            )
        if not isinstance(self.identifier, str) or not re.fullmatch(
            r"[a-z][a-z0-9_-]{0,47}", self.identifier
        ):
            raise ValueError("Invalid output preset identifier")
        if (
            not isinstance(self.name, str)
            or not self.name.strip()
            or len(self.name) > 128
            or "\0" in self.name
        ):
            raise ValueError("Output preset needs a valid name")
        if not isinstance(
            self.settings,
            (FlacSettings, Mp3Settings, WaveSettings, AlacSettings, OpusSettings),
        ):
            raise ValueError("Unknown codec settings")
        if (
            not isinstance(self.executable, str)
            or len(self.executable) > 4096
            or "\0" in self.executable
        ):
            raise ValueError("Invalid encoder executable path")
        if self.folder is not None and (
            not isinstance(self.folder, str)
            or len(self.folder) > 1024
            or "\0" in self.folder
        ):
            raise ValueError("Invalid output preset folder template")
        if any(
            type(v) is not bool
            for v in (self.enabled, self.write_tags, self.embed_cover, self.deemphasis)
        ):
            raise ValueError("Output preset switches must be boolean")

    @property
    def codec(self) -> str:
        if isinstance(self.settings, WaveSettings):
            return "wav"
        if isinstance(self.settings, FlacSettings):
            return "flac"
        if isinstance(self.settings, AlacSettings):
            return "alac"
        if isinstance(self.settings, OpusSettings):
            return "opus"
        return "mp3"

    @property
    def extension(self) -> str:
        return format_for_codec(self.codec).extension

    @property
    def lossless(self) -> bool:
        return format_for_codec(self.codec).lossless


def validate_presets(presets: tuple[OutputPreset, ...]) -> None:
    if (
        not isinstance(presets, tuple)
        or len(presets) > 16
        or any(not isinstance(p, OutputPreset) for p in presets)
    ):
        raise ValueError("Use at most 16 output presets")
    if len({p.identifier for p in presets}) != len(presets):
        raise ValueError("Output preset identifiers must be unique")


@dataclass(frozen=True, slots=True)
class EncoderConfiguration:
    """Resolved executable and audio options, captured before reading starts."""

    preset: str
    executable: str
    version: str
    options: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class AudioPicture:
    data: bytes
    role: int = 3
    description: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.data, bytes) or not self.data:
            raise ValueError("Artwork needs image bytes")
        if type(self.role) is not int or not 0 <= self.role <= 20:
            raise ValueError("Unknown artwork role")
        if not isinstance(self.description, str) or "\0" in self.description:
            raise ValueError("Invalid artwork description")


def front_cover(data: bytes) -> tuple[AudioPicture, ...]:
    return (AudioPicture(data),) if data else ()


@dataclass(frozen=True, slots=True)
class AudioTags:
    values: tuple[tuple[str, str], ...] = ()
    pictures: tuple[AudioPicture, ...] = ()

    def __post_init__(self) -> None:
        if (
            not isinstance(self.pictures, tuple)
            or any(not isinstance(p, AudioPicture) for p in self.pictures)
            or sum(len(p.data) for p in self.pictures) > 32 * 1024 * 1024
        ):
            raise ValueError("Artwork must contain at most 32 MiB of image data")
        if not isinstance(self.values, tuple) or len(self.values) > 256:
            raise ValueError("Use at most 256 immutable tag fields")
        if any(
            not isinstance(pair, tuple)
            or len(pair) != 2
            or any(not isinstance(value, str) for value in pair)
            for pair in self.values
        ):
            raise ValueError("Tag fields must be pairs of strings")
        for key, value in self.values:
            # Native metadata names are not programming-language identifiers.
            # Each codec validates its own representable field names at its boundary.
            if not key or not key.isprintable() or len(key.encode("utf-8")) > 65536:
                raise ValueError("Tag field names must be nonempty printable text")
            if "\0" in value or len(value.encode("utf-8")) > 65536:
                raise ValueError("Tag text is too long or contains a null character")
