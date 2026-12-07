"""WAV output uses the same checked publication lifecycle as external encoders."""

from collections.abc import Callable
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.codec import CodecValidation, ValidationKind
from openaudiocopy.core.models.encoding import OutputPreset, WaveSettings
from openaudiocopy.core.pcm.checksums import PcmDigest
from openaudiocopy.core.release import installed_version
from openaudiocopy.outputs.replacement import file_sha256
from openaudiocopy.outputs.wave import check_wave, write_wave

from .adapter import EncoderIdentity
from .input import EncoderMetadata
from .model import EncodingStatus


class WaveAdapter:
    @staticmethod
    def audio_options(preset: OutputPreset) -> tuple[str, ...]:
        return ("PCM signed 16-bit little-endian", "44100 Hz", "stereo")

    @staticmethod
    def validate_metadata(metadata: EncoderMetadata) -> None:
        if metadata.values or metadata.pictures:
            raise ValueError("WAV output does not retain tags or artwork")

    @staticmethod
    def resolve(preset: OutputPreset, cancel: CancellationToken) -> EncoderIdentity:
        if not isinstance(preset.settings, WaveSettings) or preset.executable:
            raise ValueError("WAV output uses the built-in writer")
        from openaudiocopy.outputs import wave

        implementation = Path(wave.__file__).resolve()
        return EncoderIdentity(
            implementation,
            "OpenAudioCopy WAV " + installed_version(),
            file_sha256(implementation, cancel),
            True,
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
        WaveAdapter.validate_metadata(tags)
        if WaveAdapter.resolve(preset, cancel) != identity:
            raise ValueError("WAV writer changed after preparation")
        write_wave(
            source,
            destination,
            expected,
            cancel,
            lambda n: progress(EncodingStatus.ENCODING, n),
        )
        return WaveAdapter.verify(
            destination,
            expected,
            tags,
            preset,
            cancel,
            lambda n: progress(EncodingStatus.CHECKING, n),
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
        check_wave(path, expected, cancel, progress)
        return CodecValidation(ValidationKind.IDENTICAL_PCM, expected.frames, expected)
