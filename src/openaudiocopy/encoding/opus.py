"""Opus encoding with packet timing and decoded output validation."""

import re
from collections.abc import Callable
from pathlib import Path

from openaudiocopy.audiofiles.opus import inspect_opus, stream_opus
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.codec import CodecValidation, ValidationKind
from openaudiocopy.core.models.encoding import OpusMode, OpusSettings, OutputPreset
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.pcm.checksums import PcmChecksums, PcmDigest
from openaudiocopy.outputs.replacement import file_sha256

from . import container_tags
from .adapter import EncoderIdentity
from .input import EncoderMetadata
from .process import EncoderError, run_process


class OpusAdapter:
    @staticmethod
    def validate_metadata(metadata: EncoderMetadata) -> None:
        container_tags.validate(metadata, alac=False)

    @staticmethod
    def resolve(preset: OutputPreset, cancel: CancellationToken) -> EncoderIdentity:
        from openaudiocopy_opus import encoder

        path = Path(preset.executable).expanduser() if preset.executable else encoder()
        if not path.is_absolute():
            raise EncoderError("Select an absolute opusenc executable path")
        path = path.resolve(strict=True)
        result = run_process((str(path), "--version"), cancel, timeout=10)
        text = (result.stdout + result.stderr).decode("utf-8", errors="replace")
        match = re.search(r"opusenc opus-tools (\d+\.\d+[^\r\n]*)", text)
        if not match:
            raise EncoderError("Select an opusenc executable")
        return EncoderIdentity(
            path, match[0], file_sha256(path, cancel), not bool(preset.executable)
        )

    @staticmethod
    def audio_options(preset: OutputPreset) -> tuple[str, ...]:
        settings = preset.settings
        assert isinstance(settings, OpusSettings)
        mode = {
            OpusMode.VBR: "--vbr",
            OpusMode.CONSTRAINED: "--cvbr",
            OpusMode.CBR: "--hard-cbr",
        }[settings.mode]
        return (
            "--quiet",
            "--raw",
            "--raw-bits",
            "16",
            "--raw-rate",
            "44100",
            "--raw-chan",
            "2",
            "--raw-endianness",
            "0",
            "--bitrate",
            str(settings.bitrate_kbps),
            "--comp",
            str(settings.complexity),
            mode,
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
            (
                str(identity.executable),
                *OpusAdapter.audio_options(preset),
                str(source),
                str(destination),
            ),
            cancel,
        )
        cancel.check()
        container_tags.write(destination, tags)
        return OpusAdapter.verify(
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
        info = inspect_opus(path, cancel)
        samples_48k = (expected.frames * 48000 + 44099) // 44100
        if (
            info.frames != expected.frames
            or info.samples_48k != samples_48k
            or info.input_rate != 44100
            or info.output_gain != 0
        ):
            raise EncoderError("Opus timing or gain differs from the encoding plan")
        container_tags.verify(path, tags)
        measured = PcmChecksums()

        def consume(block: bytes) -> None:
            cancel.check()
            measured.update(block)
            progress(measured.digest().frames)

        stream_opus(
            path,
            info.frames,
            SampleRange(SampleFramePosition(0), SampleFramePosition(info.frames)),
            cancel,
            consume,
        )
        return CodecValidation(
            kind=ValidationKind.LOSSY_AUDIO,
            source_frames=expected.frames,
            decoded=measured.digest(),
            encoder_delay=info.delay,
            encoder_padding=info.padding,
            encoded_sample_rate=48000,
            encoded_frames=info.samples_48k,
        )
