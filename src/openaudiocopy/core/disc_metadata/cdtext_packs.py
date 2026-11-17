"""CD-Text response header, pack integrity and language-block size information."""

import binascii
from collections import Counter, defaultdict
from dataclasses import dataclass

from .text_codes import CODECS

PACK_BYTES = 18
MAX_PACKS = 8 * 256


@dataclass(frozen=True, slots=True)
class Pack:
    kind: int
    track: int
    sequence: int
    position: int
    double_byte: bool
    payload: bytes


@dataclass(frozen=True, slots=True)
class Block:
    number: int
    language: int
    codec: str
    first_track: int
    last_track: int
    packs: tuple[Pack, ...]
    encoding: int


def decode_response(response: bytes) -> tuple[dict[int, list[bytes]], list[str]]:
    if not isinstance(response, bytes) or not 4 <= len(response) <= 65535:
        raise ValueError("Invalid CD-Text response length")

    total = int.from_bytes(response[:2], "big") + 2
    if total < 4 or total > len(response) or (total - 4) % PACK_BYTES:
        raise ValueError("Truncated or misaligned CD-Text response")
    if (total - 4) // PACK_BYTES > MAX_PACKS:
        raise ValueError("CD-Text response exceeds the format's pack limit")

    groups: dict[int, list[bytes]] = defaultdict(list)
    issues: list[str] = []
    for offset in range(4, total, PACK_BYTES):
        raw = response[offset : offset + PACK_BYTES]
        crc = binascii.crc_hqx(raw[:16], 0) ^ 0xFFFF
        if crc != int.from_bytes(raw[16:], "big"):
            ordinal = (offset - 4) // PACK_BYTES + 1
            issues.append(
                f"CD-Text pack {ordinal}: failed its CRC check and was omitted"
            )
            continue

        # The block selector is protected by this same CRC. A damaged header
        # must not assign its pack to an unrelated, otherwise complete language.
        groups[(raw[3] >> 4) & 7].append(raw)
    return dict(groups), issues


def validate_block(
    number: int,
    raw_packs: list[bytes],
    track_numbers: tuple[int, ...],
) -> Block:
    by_sequence: dict[int, bytes] = {}
    for raw in raw_packs:
        if not 0x80 <= raw[0] <= 0x8F:
            raise ValueError("a pack has an invalid type")
        if raw[2] in by_sequence:
            raise ValueError("duplicate pack sequence number")
        by_sequence[raw[2]] = raw

    ordered = sorted(by_sequence)
    if ordered != list(range(len(ordered))):
        raise ValueError("missing pack sequence numbers")

    packs = tuple(
        Pack(
            kind=raw[0],
            track=raw[1],
            sequence=raw[2],
            position=raw[3] & 15,
            double_byte=bool(raw[3] & 0x80),
            payload=raw[4:16],
        )
        for raw in (by_sequence[index] for index in ordered)
    )
    size_packs = [pack for pack in packs if pack.kind == 0x8F]
    if (
        len(size_packs) != 3
        or [pack.track for pack in size_packs] != [0, 1, 2]
        or any(pack.double_byte or pack.position for pack in size_packs)
    ):
        raise ValueError("incomplete or malformed size information")

    size = b"".join(pack.payload for pack in size_packs)
    counts = Counter(pack.kind for pack in packs)
    if any(size[4 + kind] != counts[0x80 + kind] for kind in range(16)):
        raise ValueError("pack counts disagree with size information")
    if size[20 + number] != ordered[-1]:
        raise ValueError("last sequence disagrees with size information")

    first, last = size[1:3]
    if first > last or any(
        track not in track_numbers for track in range(first, last + 1)
    ):
        raise ValueError("track range disagrees with the disc TOC")
    if size[0] not in CODECS:
        raise ValueError(f"unsupported character encoding 0x{size[0]:02X}")

    return Block(
        number=number,
        language=size[28 + number],
        codec=CODECS[size[0]],
        first_track=first,
        last_track=last,
        packs=packs,
        encoding=size[0],
    )
