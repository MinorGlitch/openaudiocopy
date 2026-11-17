"""Bounded Ogg pages, packet assembly and page checksum validation."""

import struct
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from openaudiocopy.core.control import CancellationToken

_REVERSED_BITS = bytes(int(f"{n:08b}"[::-1], 2) for n in range(256))
MAX_PACKET_BYTES = 32 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class OggPage:
    flags: int
    position: int
    serial: int
    sequence: int
    segments: bytes
    data: bytes


def pages(path: Path, cancel: CancellationToken) -> Iterator[OggPage]:
    with path.open("rb") as stream:
        while header := stream.read(27):
            cancel.check()
            if len(header) != 27 or header[:5] != b"OggS\0" or header[5] & ~7:
                raise ValueError("Invalid or truncated Ogg page header")
            flags, position, serial, sequence = struct.unpack_from("<BqII", header, 5)
            segments = stream.read(header[26])
            data = stream.read(sum(segments))
            if len(segments) != header[26] or len(data) != sum(segments):
                raise ValueError("Truncated Ogg page")

            raw = header[:22] + bytes(4) + header[26:] + segments + data
            # Ogg uses the unreflected form of the CRC-32 polynomial. Reverse
            # the bits around zlib's native implementation, avoiding Python
            # per-byte CRC loops while scanning a complete recording.
            crc = (~zlib.crc32(raw.translate(_REVERSED_BITS), -1)) & 0xFFFFFFFF
            checksum = crc.to_bytes(4, "big").translate(_REVERSED_BITS)
            if checksum != header[22:26]:
                raise ValueError("Ogg page checksum mismatch")

            yield OggPage(flags, position, serial, sequence, segments, data)


class PacketReader:
    def __init__(self) -> None:
        self.pending = bytearray()

    def read(self, page: OggPage) -> tuple[bytes, ...]:
        if bool(page.flags & 1) != bool(self.pending):
            raise ValueError("Ogg packet continuation is missing")
        completed = []
        offset = 0
        for size in page.segments:
            if len(self.pending) + size > MAX_PACKET_BYTES:
                raise ValueError("Ogg packet exceeds 32 MiB")
            self.pending.extend(page.data[offset : offset + size])
            offset += size
            if size < 255:
                completed.append(bytes(self.pending))
                self.pending.clear()
        return tuple(completed)
