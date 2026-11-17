"""Import file metadata and identify container information not carried over."""

import struct
from dataclasses import dataclass
from pathlib import Path

from openaudiocopy.core.models.encoding import AudioPicture, AudioTags
from openaudiocopy.encoding.metadata import read_metadata


@dataclass(frozen=True, slots=True)
class FileMetadata:
    tags: AudioTags
    warnings: tuple[str, ...] = ()


def read_file_metadata(path: Path) -> FileMetadata:
    if path.suffix.lower() == ".flac":
        metadata = read_metadata(path)
        warnings = ()
        if metadata.auxiliary_blocks:
            warnings = ("Embedded CUE/application metadata blocks will not be copied.",)
        return FileMetadata(
            AudioTags(
                metadata.tags,
                tuple(
                    AudioPicture(p.data, p.role, p.description)
                    for p in metadata.artwork
                ),
            ),
            warnings,
        )

    if path.suffix.lower() == ".mp3":
        from openaudiocopy.encoding.id3 import read_metadata as read_id3

        tags, warnings = read_id3(path)
        return FileMetadata(tags, warnings)

    if path.suffix.lower() in (".m4a", ".opus"):
        from .tagging.adapter import inspect_tags

        metadata = inspect_tags(path)
        return FileMetadata(metadata.tags, metadata.warnings)

    extra = []
    with path.open("rb") as stream:
        header = stream.read(12)
        if len(header) != 12 or header[:4] != b"RIFF" or header[8:] != b"WAVE":
            raise ValueError("Input is not RIFF WAVE")
        end = 8 + struct.unpack_from("<I", header, 4)[0]
        position = 12
        while position < end:
            stream.seek(position)
            block = stream.read(8)
            if len(block) != 8:
                raise ValueError("Truncated WAV metadata")
            name, size = struct.unpack("<4sI", block)
            position += 8 + size + size % 2
            if position > end:
                raise ValueError("Truncated WAV metadata chunk")
            if name not in (b"fmt ", b"data", b"JUNK", b"PAD "):
                extra.append(name)
    warnings = ()
    if extra:
        warnings = ("WAV metadata and non-audio chunks will not be copied.",)
    return FileMetadata(AudioTags(), warnings)
