"""Bounded Vorbis comments shared by FLAC and Opus containers."""

import struct
from dataclasses import dataclass

from openaudiocopy.core.models.tags import TagValues
from openaudiocopy.encoding.process import EncoderError


class _Reader:
    def __init__(self, data: bytes, endian: str = ">") -> None:
        self.data, self.endian, self.position = data, endian, 0

    def take(self, count: int) -> bytes:
        end = self.position + count
        if count < 0 or end > len(self.data):
            raise EncoderError("Truncated Vorbis metadata")
        value = self.data[self.position : end]
        self.position = end
        return value

    def integer(self) -> int:
        return struct.unpack(self.endian + "I", self.take(4))[0]

    def string(self) -> bytes:
        return self.take(self.integer())

    def finish(self) -> None:
        if self.position != len(self.data):
            raise EncoderError("Unexpected trailing Vorbis metadata bytes")


def validate_comment_name(name: str) -> None:
    """RFC 9639 §8.6 permits printable ASCII except '=' in comment names."""
    if not name or any(not 0x20 <= ord(c) <= 0x7E or c == "=" for c in name):
        raise EncoderError("Vorbis comment names must use printable ASCII without '='")


@dataclass(frozen=True, slots=True)
class VorbisComments:
    vendor: bytes
    values: TagValues


def read_comments(data: bytes) -> VorbisComments:
    comments, end = parse_comments(data)
    if end != len(data):
        raise EncoderError("Unexpected trailing Vorbis comment bytes")
    return comments


def parse_comments(data: bytes) -> tuple[VorbisComments, int]:
    reader = _Reader(data, "<")
    vendor = reader.string()
    count = reader.integer()
    if count > 4096:
        raise EncoderError("Too many Vorbis tags")

    values = []
    for _ in range(count):
        text = reader.string().decode("utf-8")
        key, separator, value = text.partition("=")
        if not separator:
            raise EncoderError("Invalid Vorbis tag")
        validate_comment_name(key)
        values.append((key, value))
    return VorbisComments(vendor, tuple(values)), reader.position


def write_comments(comments: VorbisComments) -> bytes:
    if len(comments.values) > 4096:
        raise EncoderError("Too many Vorbis tags")

    output = bytearray(len(comments.vendor).to_bytes(4, "little"))
    output.extend(comments.vendor)
    output.extend(len(comments.values).to_bytes(4, "little"))
    for key, value in comments.values:
        validate_comment_name(key)
        text = f"{key}={value}".encode()
        output.extend(len(text).to_bytes(4, "little"))
        output.extend(text)
    return bytes(output)
