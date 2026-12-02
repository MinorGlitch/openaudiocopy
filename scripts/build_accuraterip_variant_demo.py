"""Freeze AccurateRip answers that differ from the bundled clean-disc responses.

Each variant is derived from an album's bundled AccurateRip response, never
from what a damaged read delivered:

- unconfirmed: the third track's records keep their checksums but have no
  confirmations, which EAC reports as not present in the database;
- mismatch: every record holds the checksums of other audio, still confirmed.
"""

import hashlib
import json
import struct
from collections.abc import Callable
from pathlib import Path

from openaudiocopy.demo.catalog import ALBUMS

ROOT = Path(__file__).resolve().parents[1] / "src/openaudiocopy/demo/data"
HEADER = struct.Struct("<BIII")
TRACK = struct.Struct("<BII")

type RecordChange = Callable[[int, int, int, int], tuple[int, int, int]]


def _unconfirmed(
    ordinal: int, confidence: int, checksum: int, offset: int
) -> tuple[int, int, int]:
    if ordinal == 3:
        return 0, checksum, offset
    return confidence, checksum, offset


def _mismatch(
    ordinal: int, confidence: int, checksum: int, offset: int
) -> tuple[int, int, int]:
    return confidence, checksum ^ 0x5A5A5A5A, offset ^ 0x5A5A5A5A


def _changed(response: bytes, change: RecordChange) -> bytes:
    result = bytearray()
    position = 0
    while position < len(response):
        count, *_ = HEADER.unpack_from(response, position)
        result += response[position : position + HEADER.size]
        position += HEADER.size
        for ordinal in range(1, count + 1):
            record = TRACK.unpack_from(response, position)
            result += TRACK.pack(*change(ordinal, *record))
            position += TRACK.size
    return bytes(result)


def build() -> None:
    manifest = {}
    for album in ALBUMS:
        response = (ROOT / f"{album.key}.ar.bin").read_bytes()
        variants = {}
        for name, change in (("unconfirmed", _unconfirmed), ("mismatch", _mismatch)):
            body = _changed(response, change)
            filename = f"{album.key}.ar-{name}.bin"
            (ROOT / filename).write_bytes(body)
            variants[name] = {
                "file": filename,
                "sha256": hashlib.sha256(body).hexdigest(),
            }
        manifest[album.key] = variants
    (ROOT / "accuraterip-variants.json").write_text(
        json.dumps(manifest, indent=2) + "\n"
    )


if __name__ == "__main__":
    build()
