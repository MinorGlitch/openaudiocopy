"""Decode AccurateRip's fixed 69-byte drive-offset records, without fuzzy names."""

import struct
from dataclasses import dataclass

MAX_OFFSET_BYTES = 2 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class PublishedOffset:
    model: str
    frames: int
    confirmations: int


def normalize_model(model: str) -> str:
    # Preserve punctuation and vendor identity. Never guess using substrings.
    return " ".join(model.split()).replace(" - ", " ").casefold()


def parse_offsets(data: bytes) -> tuple[PublishedOffset, ...]:
    if not data or len(data) > MAX_OFFSET_BYTES or len(data) % 69:
        raise ValueError("Truncated or invalid AccurateRip drive-offset database")
    results = []
    for position in range(0, len(data), 69):
        record = data[position : position + 69]
        name, separator, _padding = record[2:35].partition(b"\0")
        if (
            not separator
            or not name
            or any(value < 32 or value > 126 for value in name)
        ):
            raise ValueError("Invalid drive name in AccurateRip offset database")
        results.append(
            PublishedOffset(
                model=name.decode("ascii"),
                frames=struct.unpack_from("<h", record)[0],
                confirmations=record[35],
            )
        )
    return tuple(results)


def find_offset(
    records: tuple[PublishedOffset, ...], model: str
) -> PublishedOffset | None:
    matches = tuple(
        record
        for record in records
        if normalize_model(record.model) == normalize_model(model)
    )
    if not matches:
        return None
    if len({record.frames for record in matches}) != 1:
        raise ValueError("Conflicting published offsets for this exact drive model")
    best = max(matches, key=lambda record: record.confirmations)
    if best.confirmations == 0:
        return None
    return best
