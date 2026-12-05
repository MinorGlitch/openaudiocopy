"""Native codec settings and immutable metadata, independent of executables and UI."""

import re
from dataclasses import dataclass, field
from enum import StrEnum

from openaudiocopy.core.encoding.command_line import TOKEN, check_template
from openaudiocopy.core.encoding.command_templates import template_for
from openaudiocopy.core.encoding.extra_options import check_extra_options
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


class Mp3ChannelMode(StrEnum):
    """EAC's Output mode for LAME."""

    STEREO = "stereo"
    JOINT = "joint"
    DUAL = "dual"
    MONO = "mono"


MP3_BITRATES = (32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)
# LAME's own -q and -B when none is given.
LAME_DEFAULT_QUALITY = 3
LAME_MAX_BITRATE = 320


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
    # EAC's LAME options: Output mode, Quality (LAME's -q, 0 best to 9
    # fastest), Maximum VBR bitrate and Insert CRC checksum.
    channel_mode: Mp3ChannelMode = Mp3ChannelMode.JOINT
    quality: int = LAME_DEFAULT_QUALITY
    max_bitrate_kbps: int = LAME_MAX_BITRATE
    crc: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.mode, BitrateMode):
            raise ValueError("Unknown MP3 bitrate mode")
        if type(self.bitrate_kbps) is not int or self.bitrate_kbps not in (
            MP3_BITRATES
        ):
            raise ValueError("Unsupported MP3 bitrate")
        if self.mode == BitrateMode.CBR and self.bitrate_kbps < 64:
            raise ValueError("LAME CBR needs at least 64 kbps to retain gapless timing")
        if type(self.vbr_quality) is not int or not 0 <= self.vbr_quality <= 9:
            raise ValueError("MP3 VBR quality must be between 0 and 9")
        if not isinstance(self.channel_mode, Mp3ChannelMode):
            raise ValueError("Unknown MP3 output mode")
        if type(self.quality) is not int or not 0 <= self.quality <= 9:
            raise ValueError("MP3 quality must be between 0 and 9")
        if (
            type(self.max_bitrate_kbps) is not int
            or self.max_bitrate_kbps not in MP3_BITRATES
        ):
            raise ValueError("Unsupported maximum MP3 bitrate")
        # LAME lowers an average bitrate to the maximum, which would no
        # longer be the preset's.
        if self.mode == BitrateMode.ABR and self.max_bitrate_kbps < self.bitrate_kbps:
            raise ValueError("The maximum bitrate is below the average bitrate")
        if type(self.crc) is not bool:
            raise ValueError("MP3 CRC choice must be true or false")


COMMAND_EXTENSION = re.compile(r"[A-Za-z0-9]{1,7}")


@dataclass(frozen=True, slots=True)
class CommandSettings:
    """A user's own command-line encoder, like EAC's External Compression.

    OAC writes a temporary WAV file, runs the program with the arguments and
    takes the file it writes. The file is not decoded and checked, and OAC
    does not tag it; tags reach it through the arguments' placeholders.
    """

    # The template the arguments started from (command_templates.TEMPLATES).
    scheme: str = "user"
    extension: str = "mp3"
    arguments: str = "%source% %dest%"
    # Values for %bitrate%, %ishigh%/%islow% and %crcenabled%.
    bitrate_kbps: int = 192
    high_quality: bool = True
    crc: bool = False
    # EAC's "Check for external programs return code".
    check_exit_code: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.scheme, str) or not re.fullmatch(
            r"[a-z0-9_-]{1,32}", self.scheme
        ):
            raise ValueError("Unknown command-line encoder scheme")
        if not isinstance(self.extension, str) or not COMMAND_EXTENSION.fullmatch(
            self.extension
        ):
            raise ValueError(
                "The file extension needs 1 to 7 letters or digits, without a dot"
            )
        if not isinstance(self.arguments, str):
            raise ValueError("Invalid command-line options")
        check_template(self.arguments)
        if not any(m[1].lower() == "dest" for m in TOKEN.finditer(self.arguments)):
            raise ValueError(
                "The command line needs %dest%, where the encoder writes its file"
            )
        if type(self.bitrate_kbps) is not int or not 8 <= self.bitrate_kbps <= 1411:
            raise ValueError("The bit rate must be between 8 and 1411 kbps")
        if any(
            type(value) is not bool
            for value in (self.high_quality, self.crc, self.check_exit_code)
        ):
            raise ValueError("Command-line encoder switches must be boolean")


# A plain union, not a `type` alias: saved records look through it.
CodecSettings = (
    FlacSettings
    | Mp3Settings
    | WaveSettings
    | AlacSettings
    | OpusSettings
    | CommandSettings
)


@dataclass(frozen=True, slots=True)
class OutputPreset:
    identifier: str = "flac"
    name: str = "FLAC"
    settings: CodecSettings = field(default_factory=FlacSettings)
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
    # The user's own options for a bundled encoder, added after OAC's. The
    # file is still decoded and checked. A command-line encoder has its whole
    # command line in its settings instead.
    extra_options: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.replay_gain, GainMode):
            raise ValueError("Unknown ReplayGain scan mode")
        if self.replay_gain != GainMode.OFF and (
            isinstance(self.settings, (WaveSettings, CommandSettings))
            or not self.write_tags
        ):
            raise ValueError(
                "ReplayGain output needs a tagged format with tags enabled"
            )
        # A command-line encoder's tags come through its command line; for an
        # MP3 file OAC can also add an ID3 tag afterwards, EAC's "Add ID3 tag".
        if (
            isinstance(self.settings, CommandSettings)
            and self.write_tags
            and self.settings.extension.lower() != "mp3"
        ):
            raise ValueError("Add ID3 tag is only for MP3 files")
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
            (
                FlacSettings,
                Mp3Settings,
                WaveSettings,
                AlacSettings,
                OpusSettings,
                CommandSettings,
            ),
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
        if not isinstance(self.extra_options, str):
            raise ValueError("Invalid additional command-line options")
        check_extra_options(self.codec, self.extra_options)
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
        if isinstance(self.settings, CommandSettings):
            return "command"
        return "mp3"

    @property
    def extension(self) -> str:
        if isinstance(self.settings, CommandSettings):
            return "." + self.settings.extension
        return format_for_codec(self.codec).extension

    @property
    def lossless(self) -> bool:
        if isinstance(self.settings, CommandSettings):
            return template_for(self.settings.scheme).lossless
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
