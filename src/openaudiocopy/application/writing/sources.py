"""Inspect inputs once and decode whole streams before cutting disc audio."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from openaudiocopy.audiofiles.metadata import FileMetadata, read_file_metadata
from openaudiocopy.audiofiles.native_pcm import NativePcmFile
from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.pcm import CD_PCM, UnsupportedPcmFormat
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.pcm.conversion import (
    CdPcmConverter,
    converted_frames,
    validate_import_format,
)


@dataclass(frozen=True, slots=True)
class DiscSource:
    audio: FileSource | NativePcmFile
    frames: int
    metadata: FileMetadata
    conversion: bool = False

    @property
    def name(self) -> str:
        return str(self.audio.path)

    def decode(
        self, cancel: CancellationToken, consume: Callable[[bytes], None]
    ) -> None:
        self.audio.check_identity()
        if isinstance(self.audio, NativePcmFile):
            converter = CdPcmConverter(
                self.audio.format, self.audio.frames, cancel, consume
            )
            self.audio.stream(cancel, converter.write)
            converter.finish()
        else:
            whole = SampleRange(
                SampleFramePosition(0), SampleFramePosition(self.frames)
            )
            self.audio.stream((whole,), cancel, consume)
        self.audio.check_identity()


def inspect_source(path: Path, cancel: CancellationToken) -> DiscSource:
    cancel.check()
    try:
        audio: FileSource | NativePcmFile = FileSource.inspect(path, cancel)
        frames = audio.frames
        conversion = False
    except UnsupportedPcmFormat:
        audio = NativePcmFile.inspect(path)
        validate_import_format(audio.format)
        frames = converted_frames(audio.frames, audio.format.sample_rate)
        conversion = audio.format != CD_PCM
    metadata = read_file_metadata(audio.path)
    audio.check_identity()
    cancel.check()
    if not frames:
        raise ValueError("The source contains no audio")
    return DiscSource(
        audio=audio, frames=frames, metadata=metadata, conversion=conversion
    )
