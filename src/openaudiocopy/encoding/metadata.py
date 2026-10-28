"""Read bounded FLAC metadata for exact tag, artwork and PCM-format validation."""

import struct
from dataclasses import dataclass
from pathlib import Path

from openaudiocopy.images import ImageInfo

from .input import PreparedArtwork
from .process import EncoderError


@dataclass(frozen=True, slots=True)
class FlacMetadata:
    frames: int
    tags: tuple[tuple[str, str], ...]
    artwork: tuple[PreparedArtwork, ...]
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


def validate_comment_name(name: str) -> None:
    """RFC 9639 §8.6 permits printable ASCII except '=' in comment names."""
    if not name or any(not 0x20 <= ord(c) <= 0x7E or c == "=" for c in name):
        raise EncoderError("FLAC comment names must use printable ASCII without '='")


def read_metadata(path: Path) -> FlacMetadata:
    tags = []
    pictures = []
    auxiliary = []
    frames = None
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
                if (
                    packed >> 44,
                    ((packed >> 41) & 7) + 1,
                    ((packed >> 36) & 31) + 1,
                ) != (44100, 2, 16):
                    raise EncoderError("FLAC output changed the PCM format")
                frames = packed & ((1 << 36) - 1)
            elif kind == 4:
                if seen_comment:
                    raise EncoderError("Duplicate FLAC comment block")
                seen_comment = True
                reader = _Reader(block, "<")
                reader.string()  # Vendor text is encoder-owned.
                count = reader.integer()
                if count > 4096:
                    raise EncoderError("Too many FLAC tags")
                for _ in range(count):
                    value = reader.string().decode("utf-8")
                    key, separator, value = value.partition("=")
                    if not separator:
                        raise EncoderError("Invalid FLAC tag")
                    validate_comment_name(key)
                    tags.append((key.upper(), value))
                reader.finish()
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
    assert frames is not None
    return FlacMetadata(frames, tuple(tags), tuple(pictures), tuple(auxiliary))
