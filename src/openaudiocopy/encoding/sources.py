"""Validate read-only audio inputs and decode them into an owned attempt directory."""

from collections.abc import Callable
from pathlib import Path

from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.pcm.checksums import PcmChecksums
from openaudiocopy.outputs.replacement import file_sha256

from .model import AudioFileInput, EncodingStatus, PcmArtifact


def validate_input(source: AudioFileInput, cancel: CancellationToken) -> FileSource:
    audio = FileSource(source.path, source.digest.frames, source.identity)
    audio.check_identity()
    if file_sha256(source.path, cancel) != source.sha256:
        raise ValueError("The input file changed since conversion was prepared")
    audio.check_identity()
    return audio


def prepare_pcm(
    source: AudioFileInput | PcmArtifact,
    directory: Path,
    cancel: CancellationToken,
    progress: Callable[[str, int], None],
) -> Path:
    checksums = PcmChecksums()
    if isinstance(source, AudioFileInput):
        audio = validate_input(source, cancel)
        path = directory / "input.pcm"
        with path.open("xb") as stream:

            def consume(block: bytes) -> None:
                cancel.check()
                stream.write(block)
                checksums.update(block)
                progress(EncodingStatus.DECODING, checksums.digest().frames)

            progress(EncodingStatus.DECODING, 0)
            region = SampleRange(
                SampleFramePosition(0), SampleFramePosition(audio.frames)
            )
            audio.stream((region,), cancel, consume)
    else:
        path = source.path
        progress(EncodingStatus.CHECKING, 0)
        with path.open("rb") as stream:
            while block := stream.read(262144):
                cancel.check()
                checksums.update(block)
                progress(EncodingStatus.CHECKING, checksums.digest().frames)
    if checksums.digest() != source.digest:
        raise ValueError("Input PCM differs from the prepared digest")
    return path
