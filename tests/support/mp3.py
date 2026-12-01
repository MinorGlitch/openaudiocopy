"""The MP3 output preset and an independent MP3 decoder."""

from pathlib import Path

from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.encoding import Mp3Settings, OutputPreset
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange


def decode(path: Path, start: int = 0, end: int | None = None) -> bytes:
    source = FileSource.inspect(path)
    blocks = []
    source.stream(
        (
            SampleRange(
                SampleFramePosition(start),
                SampleFramePosition(source.frames if end is None else end),
            ),
        ),
        CancellationToken(),
        blocks.append,
    )
    return b"".join(blocks)


MP3 = OutputPreset(identifier="mp3", name="Portable MP3", settings=Mp3Settings())
