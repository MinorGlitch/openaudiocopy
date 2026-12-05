"""Typed LAME encoding and independent mpg123/structure/ID3 validation."""

import re
from collections.abc import Callable
from pathlib import Path

from openaudiocopy.audiofiles.mp3 import inspect_mp3, stream_mp3
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.encoding.extra_options import check_extra_options
from openaudiocopy.core.models.codec import CodecValidation, ValidationKind
from openaudiocopy.core.models.encoding import (
    LAME_DEFAULT_QUALITY,
    LAME_MAX_BITRATE,
    BitrateMode,
    Mp3ChannelMode,
    Mp3Settings,
    OutputPreset,
)
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.pcm.checksums import PcmChecksums, PcmDigest
from openaudiocopy.outputs.replacement import file_sha256

from .adapter import EncoderIdentity
from .id3 import validate_metadata, verify_metadata, write_metadata
from .input import EncoderMetadata
from .process import EncoderError, run_process

# LAME's options for each output mode. For raw input "-m m" would mean mono
# input, so the CD's stereo is mixed down with "-a" instead.
CHANNEL_MODES = {
    Mp3ChannelMode.STEREO: ("-m", "s"),
    Mp3ChannelMode.JOINT: ("-m", "j"),
    Mp3ChannelMode.DUAL: ("-m", "d"),
    Mp3ChannelMode.MONO: ("-a",),
}


class Mp3Adapter:
    validate_metadata = staticmethod(validate_metadata)

    @staticmethod
    def resolve(preset: OutputPreset, cancel: CancellationToken) -> EncoderIdentity:
        from openaudiocopy_mp3 import encoder

        path = Path(preset.executable).expanduser() if preset.executable else encoder()
        if not path.is_absolute():
            raise EncoderError("Select an absolute LAME executable path")
        path = path.resolve(strict=True)
        result = run_process((str(path), "--version"), cancel, timeout=10)
        version = result.stdout.decode("utf-8", errors="replace").partition("\n")[0]
        match = re.search(r"LAME.*version (\d+)\.(\d+)", version)
        if not match or tuple(map(int, match.groups())) < (3, 100):
            raise EncoderError("Select LAME version 3.100 or newer")
        return EncoderIdentity(
            path, version, file_sha256(path, cancel), not bool(preset.executable)
        )

    @staticmethod
    def audio_options(preset: OutputPreset) -> tuple[str, ...]:
        return (
            "--silent",
            "-r",
            "-s",
            "44.1",
            "--bitwidth",
            "16",
            "--signed",
            "--little-endian",
            *Mp3Adapter.encoding_options(preset),
        )

    @staticmethod
    def encoding_options(preset: OutputPreset) -> tuple[str, ...]:
        """The options that shape the file, without OAC's raw input format."""
        settings = preset.settings
        assert isinstance(settings, Mp3Settings)
        options = (
            "--resample",
            "44.1",
            *CHANNEL_MODES[settings.channel_mode],
            "--noreplaygain",
        )
        # LAME's own defaults are left out, so the command line names only
        # what the preset changes.
        if settings.quality != LAME_DEFAULT_QUALITY:
            options += ("-q", str(settings.quality))
        if settings.crc:
            options += ("-p",)
        if (
            settings.mode != BitrateMode.CBR
            and settings.max_bitrate_kbps != LAME_MAX_BITRATE
        ):
            options += ("-B", str(settings.max_bitrate_kbps))
        if settings.mode == BitrateMode.CBR:
            return options + ("--cbr", "-b", str(settings.bitrate_kbps))
        if settings.mode == BitrateMode.ABR:
            return options + ("--abr", str(settings.bitrate_kbps))
        return options + ("-V", str(settings.vbr_quality))

    @staticmethod
    def command(
        preset: OutputPreset,
        executable: str,
        source: str,
        destination: str,
        tag_arguments: tuple[str, ...] = (),
    ) -> tuple[str, ...]:
        """The lame command OAC runs, with the user's own options after OAC's.

        OAC writes the ID3 tag itself after encoding.
        """
        return (
            executable,
            *Mp3Adapter.audio_options(preset),
            *check_extra_options("mp3", preset.extra_options),
            source,
            destination,
        )

    @staticmethod
    def encode(
        source: Path,
        destination: Path,
        expected: PcmDigest,
        tags: EncoderMetadata,
        preset: OutputPreset,
        identity: EncoderIdentity,
        cancel: CancellationToken,
        progress: Callable[[str, int], None],
    ) -> CodecValidation:
        if file_sha256(identity.executable, cancel) != identity.sha256:
            raise EncoderError("Encoder executable changed after preparation")
        progress("Encoding", 0)
        run_process(
            Mp3Adapter.command(
                preset, str(identity.executable), str(source), str(destination)
            ),
            cancel,
        )
        cancel.check()
        write_metadata(destination, tags, frames=expected.frames)
        progress("Checking decoded PCM", 0)
        return Mp3Adapter.verify(
            destination,
            expected,
            tags,
            preset,
            cancel,
            lambda n: progress("Checking decoded PCM", n),
        )

    @staticmethod
    def verify(
        path: Path,
        expected: PcmDigest,
        tags: EncoderMetadata,
        preset: OutputPreset,
        cancel: CancellationToken,
        progress: Callable[[int], None],
    ) -> CodecValidation:
        info = inspect_mp3(path, cancel)
        if not info.gapless or info.music_crc is None or info.frames != expected.frames:
            raise EncoderError("MP3 gapless length differs from the encoding plan")
        settings = preset.settings
        assert isinstance(settings, Mp3Settings)
        if settings.mode == BitrateMode.CBR and (
            info.mode != 1 or info.bitrates != (settings.bitrate_kbps,)
        ):
            raise EncoderError("MP3 constant bitrate differs from the preset")
        if settings.mode == BitrateMode.ABR and (
            info.mode != 2 or info.target_bitrate != min(255, settings.bitrate_kbps)
        ):
            raise EncoderError("MP3 average bitrate differs from the preset")
        if settings.mode == BitrateMode.VBR and (
            info.mode not in (3, 4, 5, 6)
            or info.quality is None
            or not 91 - 10 * settings.vbr_quality
            <= info.quality
            <= 100 - 10 * settings.vbr_quality
        ):
            raise EncoderError("MP3 variable bitrate mode differs from the preset")
        verify_metadata(path, tags)
        measured = PcmChecksums()

        def consume(block: bytes) -> None:
            cancel.check()
            measured.update(block)
            progress(measured.digest().frames)

        stream_mp3(
            path,
            SampleRange(SampleFramePosition(0), SampleFramePosition(info.frames)),
            cancel,
            consume,
        )
        return CodecValidation(
            ValidationKind.LOSSY_AUDIO,
            expected.frames,
            measured.digest(),
            info.delay,
            info.padding,
        )
