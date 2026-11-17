"""Bounded decoding of concatenated AccurateRip disc responses."""

import hashlib
import struct
from dataclasses import dataclass
from pathlib import Path

from .disc import AccurateRipDiscId

MAX_DATABASE_BYTES = 16 * 1024 * 1024
HEADER = struct.Struct("<BIII")
TRACK = struct.Struct("<BII")


class AccurateRipDataError(ValueError):
    """The offline response is incomplete and cannot verify the requested audio."""


@dataclass(frozen=True, slots=True)
class TrackRecord:
    confidence: int
    checksum: int
    offset_checksum: int


@dataclass(frozen=True, slots=True)
class AccurateRipDatabase:
    disc: AccurateRipDiscId
    tracks: tuple[tuple[TrackRecord, ...], ...]
    source_sha256: str
    matching_blocks: int


def parse_database(data: bytes, expected: AccurateRipDiscId) -> AccurateRipDatabase:
    if len(data) > MAX_DATABASE_BYTES:
        raise AccurateRipDataError("Offline AccurateRip response exceeds 16 MiB")

    records: list[list[TrackRecord]] = [[] for _ in range(expected.tracks)]
    position = 0
    matching = 0

    while position < len(data):
        if len(data) - position < HEADER.size:
            raise AccurateRipDataError("Truncated AccurateRip disc header")

        count, id1, id2, cddb = HEADER.unpack_from(data, position)
        position += HEADER.size

        if not 1 <= count <= 99:
            raise AccurateRipDataError("Invalid AccurateRip audio-track count")

        end = position + count * TRACK.size
        if end > len(data):
            raise AccurateRipDataError("Truncated AccurateRip track records")

        if (count, id1, id2, cddb) == (
            expected.tracks,
            expected.id1,
            expected.id2,
            expected.cddb,
        ):
            for track in records:
                track.append(TrackRecord(*TRACK.unpack_from(data, position)))
                position += TRACK.size

            matching += 1

        position = end

    return AccurateRipDatabase(
        expected,
        tuple(tuple(track) for track in records),
        hashlib.sha256(data).hexdigest(),
        matching,
    )


def read_database(path: Path, expected: AccurateRipDiscId) -> AccurateRipDatabase:
    with path.open("rb") as source:
        data = source.read(MAX_DATABASE_BYTES + 1)

    return parse_database(data, expected)
