"""ALAC encoding through refalac with exact decoded-PCM validation."""

import re
from collections.abc import Callable
from pathlib import Path

from openaudiocopy.audiofiles.alac import stream_alac
from openaudiocopy.audiofiles.mp4_structure import inspect_alac
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.encoding.extra_options import check_extra_options
from openaudiocopy.core.models.codec import CodecValidation, ValidationKind
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.pcm.checksums import PcmChecksums, PcmDigest
from openaudiocopy.outputs.replacement import file_sha256

from . import container_tags
from .adapter import EncoderIdentity
from .input import EncoderMetadata
from .process import EncoderError, run_process


class AlacAdapter:
    @staticmethod
    def validate_metadata(metadata: EncoderMetadata) -> None:
        container_tags.validate(metadata, alac=True)

    @staticmethod
    def resolve(preset: OutputPreset, cancel: CancellationToken) -> EncoderIdentity:
        from openaudiocopy_alac import executable

        path = (
            Path(preset.executable).expanduser() if preset.executable else executable()
        )
        if not path.is_absolute():
            raise EncoderError("Select an absolute refalac executable path")
        path = path.resolve(strict=True)
        result = run_process((str(path), "--check"), cancel, timeout=10)
        text = (result.stdout + result.stderr).decode("utf-8", errors="replace")
        match = re.search(r"refalac(?:64)? (\d+\.\d+)", text)
        if not match:
            raise EncoderError("Select a refalac executable")
        return EncoderIdentity(
            path, match[0], file_sha256(path, cancel), not bool(preset.executable)
        )

    @staticmethod
    def audio_options(preset: OutputPreset) -> tuple[str, ...]:
        return (
            "--silent",
            "--raw",
            "--raw-format",
            "S16L",
            "--raw-rate",
            "44100",
            "--raw-channels",
            "2",
        )

    @staticmethod
    def encoding_options(preset: OutputPreset) -> tuple[str, ...]:
        """refalac has no options that shape the file; ALAC is lossless."""
        return ()

    @staticmethod
    def command(
        preset: OutputPreset,
        executable: str,
        source: str,
        destination: str,
        tag_arguments: tuple[str, ...] = (),
    ) -> tuple[str, ...]:
        """The refalac command OAC runs, with the user's own options after OAC's.

        OAC writes the tags itself after encoding.
        """
        return (
            executable,
            *AlacAdapter.audio_options(preset),
            *check_extra_options("alac", preset.extra_options),
            "-o",
            destination,
            source,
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
            AlacAdapter.command(
                preset, str(identity.executable), str(source), str(destination)
            ),
            cancel,
        )
        cancel.check()
        container_tags.write(destination, tags)
        return AlacAdapter.verify(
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
        info = inspect_alac(path, cancel)
        if info.frames != expected.frames:
            raise EncoderError("ALAC length differs from the encoding plan")
        container_tags.verify(path, tags)
        measured = PcmChecksums()

        def consume(block: bytes) -> None:
            cancel.check()
            measured.update(block)
            progress(measured.digest().frames)

        stream_alac(
            path,
            SampleRange(SampleFramePosition(0), SampleFramePosition(info.frames)),
            cancel,
            consume,
        )
        digest = measured.digest()
        if digest != expected:
            raise EncoderError("ALAC decoded audio differs from the original PCM")
        return CodecValidation(
            kind=ValidationKind.IDENTICAL_PCM,
            source_frames=expected.frames,
            decoded=digest,
            encoded_frames=info.frames,
        )
