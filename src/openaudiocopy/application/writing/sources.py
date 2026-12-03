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
class GeneratedAudio:
    """CD audio made on demand, such as EAC's offset test CD.

    It has no file: `path` only names it, and `render(start, frames)` returns
    its PCM. Its content never changes, so its identity always holds.
    """

    path: Path
    frames: int
    render: Callable[[int, int], bytes]

    @property
    def identity(self) -> tuple[str, int]:
        return (str(self.path), self.frames)

    def check_identity(self) -> None:
        return None

    def stream(
        self,
        ranges: tuple[SampleRange, ...],
        cancel: CancellationToken,
        consume: Callable[[bytes], None],
    ) -> None:
        for requested in ranges:
            position = int(requested.start)
            while position < int(requested.end):
                cancel.check()
                count = min(65536, int(requested.end) - position)
                consume(self.render(position, count))
                position += count


@dataclass(frozen=True, slots=True)
class DiscSource:
    audio: FileSource | NativePcmFile | GeneratedAudio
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

    def stream_range(
        self,
        start: int,
        frames: int,
        cancel: CancellationToken,
        consume: Callable[[bytes], None],
    ) -> None:
        """Decode part of the source as CD PCM, for playback of a layout."""
        if start < 0 or frames <= 0 or start + frames > self.frames:
            raise ValueError("The requested audio lies outside its source")

        if isinstance(self.audio, (FileSource, GeneratedAudio)):
            self.audio.check_identity()
            requested = SampleRange(
                SampleFramePosition(start), SampleFramePosition(start + frames)
            )
            self.audio.stream((requested,), cancel, consume)
            return

        # Converted audio has no addressed reads; decode from the beginning
        # and keep only the requested frames.
        skip = start * 4
        remaining = frames * 4

        def keep(block: bytes) -> None:
            nonlocal skip, remaining
            if skip:
                dropped = min(skip, len(block))
                skip -= dropped
                block = block[dropped:]
            if block and remaining:
                kept = block[:remaining]
                remaining -= len(kept)
                consume(kept)
            if not remaining:
                raise _RangeComplete

        try:
            self.decode(cancel, keep)
        except _RangeComplete:
            return


class _RangeComplete(Exception):
    """Ends decoding once a requested range has been delivered."""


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
