"""Inspect bounded FLAC metadata; callers validate their required PCM format."""

import struct
from dataclasses import dataclass
from pathlib import Path

from openaudiocopy.audiofiles.vorbis import read_comments
from openaudiocopy.core.models.pcm import PcmFormat
from openaudiocopy.images import ImageInfo

from .input import PreparedArtwork
from .process import EncoderError


@dataclass(frozen=True, slots=True)
class FlacMetadata:
    frames: int
    tags: tuple[tuple[str, str], ...]
    artwork: tuple[PreparedArtwork, ...]
    format: PcmFormat
    auxiliary_blocks: tuple[int, ...] = ()

    @property
    def pictures(self) -> tuple[bytes, ...]:
        return tuple(p.data for p in self.artwork if p.role == 3)

    @property
    def picture_info(self) -> tuple[ImageInfo, ...]:
        return tuple(p.info for p in self.artwork if p.role == 3)


class _Reader:
    def __init__(self, data: bytes, endian: str = ">") -> None:
        self.data, self.endian, self.position = data, endian, 0

    def take(self, count: int) -> bytes:
        end = self.position + count
        if count < 0 or end > len(self.data):
            raise EncoderError("Truncated FLAC metadata")
        value = self.data[self.position : end]
        self.position = end
        return value

    def integer(self) -> int:
        return struct.unpack(self.endian + "I", self.take(4))[0]

    def string(self) -> bytes:
        return self.take(self.integer())

    def finish(self) -> None:
        if self.position != len(self.data):
            raise EncoderError("Unexpected trailing FLAC metadata bytes")


def read_metadata(path: Path) -> FlacMetadata:
    tags = []
    pictures = []
    auxiliary = []
    frames = None
    pcm_format = None
    seen_comment = False
    consumed = 0
    with path.open("rb") as stream:
        if stream.read(4) != b"fLaC":
            raise EncoderError("Output is not a native FLAC file")
        while True:
            header = stream.read(4)
            if len(header) != 4:
                raise EncoderError("Missing FLAC metadata header")
            size = int.from_bytes(header[1:], "big")
            consumed += size + 4
            if consumed > 32 * 1024 * 1024:
                raise EncoderError("FLAC metadata exceeds the size limit")
            block = stream.read(size)
            if len(block) != size:
                raise EncoderError("Truncated FLAC metadata block")
            kind = header[0] & 0x7F
            if frames is None and kind != 0:
                raise EncoderError("FLAC STREAMINFO must be first")
            if kind == 0:
                if frames is not None or size != 34:
                    raise EncoderError("Invalid FLAC STREAMINFO")
                packed = int.from_bytes(block[10:18], "big")
                try:
                    pcm_format = PcmFormat(
                        sample_rate=packed >> 44,
                        channels=((packed >> 41) & 7) + 1,
                        bits_per_sample=((packed >> 36) & 31) + 1,
                    )
                except ValueError as error:
                    raise EncoderError("Invalid FLAC PCM format") from error
                # RFC 9639 section 8.2: the field can encode 1-32, but
                # bit depths below four are invalid. Rate zero is invalid too.
                if pcm_format.bits_per_sample < 4:
                    raise EncoderError("Invalid FLAC PCM format")
                frames = packed & ((1 << 36) - 1)
            elif kind == 4:
                if seen_comment:
                    raise EncoderError("Duplicate FLAC comment block")
                seen_comment = True
                tags.extend(
                    (key.upper(), value) for key, value in read_comments(block).values
                )
            elif kind == 6:
                reader = _Reader(block)
                role = reader.integer()
                media_type = reader.string().decode("ascii")
                description = reader.string().decode("utf-8")
                info = ImageInfo(
                    media_type=media_type,
                    width=reader.integer(),
                    height=reader.integer(),
                    depth=reader.integer(),
                    colors=reader.integer(),
                )
                picture = reader.string()
                reader.finish()
                pictures.append(PreparedArtwork(picture, info, role, description))
            elif kind not in (1, 3):
                auxiliary.append(kind)
            if header[0] & 0x80:
                break
    assert frames is not None and pcm_format is not None
    return FlacMetadata(
        frames=frames,
        tags=tuple(tags),
        artwork=tuple(pictures),
        format=pcm_format,
        auxiliary_blocks=tuple(auxiliary),
    )
