"""Read and author bounded CD-Text pack files without device response padding."""

import binascii
from collections import Counter

from .cdtext import DiscTextBlock, DiscTextResult, parse_cd_text
from .cdtext_packs import MAX_PACKS, PACK_BYTES, decode_response, validate_block
from .identifiers import valid_catalog, valid_isrc
from .text_codes import CODECS

MAX_CDT_BYTES = MAX_PACKS * PACK_BYTES + 4
_TEXT_KINDS = {
    "TITLE": 0x80,
    "ARTIST": 0x81,
    "LYRICIST": 0x82,
    "COMPOSER": 0x83,
    "ARRANGER": 0x84,
    "COMMENT": 0x85,
    "DISC_ID": 0x86,
    "GENRE": 0x87,
    "BARCODE": 0x8E,
    "ISRC": 0x8E,
}


def _response(data: bytes) -> bytes:
    if not isinstance(data, bytes) or not 18 <= len(data) <= MAX_CDT_BYTES:
        raise ValueError("Invalid CD-Text file length")

    residue = len(data) % PACK_BYTES
    if residue == 4:
        if int.from_bytes(data[:2], "big") + 2 != len(data):
            raise ValueError("CD-Text response length does not match the file")
        return data
    if residue == 1 and data[-1] == 0:
        data = data[:-1]  # Sony pack files may include one final null byte.
    elif residue:
        raise ValueError("CD-Text file contains an incomplete pack")

    return (len(data) + 2).to_bytes(2, "big") + b"\0\0" + data


def parse_cdt(data: bytes, track_numbers: tuple[int, ...]) -> DiscTextResult:
    """Import raw packs, an exact MMC response, or Sony's final-null variant.

    A file is supplied as a complete artifact: corrupt packs and incomplete
    blocks fail import. Valid unsupported fields remain visible as notices.
    """
    response = _response(data)
    groups, issues = decode_response(response)
    if issues:
        raise ValueError(issues[0])
    if not groups:
        raise ValueError("CD-Text file contains no language blocks")

    # Hardware acquisition may salvage a separate readable language block.
    # A file import must not silently discard a malformed block.
    for number, packs in groups.items():
        validate_block(number, packs, track_numbers)
    result = parse_cd_text(response, track_numbers)
    if len(result.blocks) != len(groups):
        raise ValueError("; ".join(result.issues))
    return result


def _encoded(value: str, codec: str) -> bytes:
    if not isinstance(value, str) or len(value) > 3036:
        raise ValueError("CD-Text field is too long or is not text")
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError("CD-Text fields cannot contain control characters")
    try:
        raw = value.encode(codec, errors="strict")
    except UnicodeEncodeError as error:
        raise ValueError(f"CD-Text cannot represent this text in {codec}") from error
    if raw.decode(codec, errors="strict") != value:
        raise ValueError(f"CD-Text would change this text in {codec}")
    return raw


def _fields(block: DiscTextBlock, tracks: tuple[int, ...]) -> dict[int, dict[int, str]]:
    if (
        type(block.number) is not int
        or not 0 <= block.number <= 7
        or type(block.language) is not int
        or not 0 <= block.language <= 127
        or type(block.encoding) is not int
        or block.encoding not in CODECS
    ):
        raise ValueError("Invalid CD-Text block, language or encoding")

    values: dict[int, dict[int, str]] = {}
    for field in block.fields:
        if (
            type(field.track) is not int
            or field.track not in (0, *tracks)
            or field.name not in _TEXT_KINDS
        ):
            raise ValueError("CD-Text field or track is unsupported")
        if field.name in ("DISC_ID", "GENRE", "BARCODE") and field.track:
            raise ValueError(f"CD-Text {field.name} belongs to the disc")
        if field.name == "ISRC" and not field.track:
            raise ValueError("CD-Text ISRC belongs to a track")

        kind = _TEXT_KINDS[field.name]
        fields = values.setdefault(kind, {})
        if field.track in fields:
            raise ValueError("CD-Text defines the same field and track twice")
        if not isinstance(field.value, str):
            raise ValueError("CD-Text fields must be text")
        if field.value and field.name == "BARCODE" and not valid_catalog(field.value):
            raise ValueError("Invalid CD-Text catalog number")
        if field.value and field.name == "ISRC" and not valid_isrc(field.value):
            raise ValueError("Invalid CD-Text ISRC")
        fields[field.track] = field.value
    return values


def _text_packs(
    block: DiscTextBlock,
    tracks: tuple[int, ...],
) -> list[bytes]:
    packs: list[bytes] = []
    for kind, values in sorted(_fields(block, tracks).items()):
        if not any(values.values()):
            continue
        codec = CODECS[block.encoding] if kind <= 0x85 else "ascii"
        width = 2 if kind <= 0x85 and block.encoding == 0x80 else 1
        numbers = (0,) if kind in (0x86, 0x87) else (0, *tracks)
        payload = bytearray()
        header = b""
        previous = ""

        for track in numbers:
            value = values.get(track, "")
            raw = _encoded(value, codec)
            if value and track > tracks[0] and value == previous:
                raw = b"\t" * width
            raw += bytes(width)
            if kind == 0x87:
                raw = b"\0\x01" + raw  # Genre "not defined", followed by text.

            for position, byte in enumerate(raw):
                if not payload:
                    consumed = position - (2 if kind == 0x87 else 0)
                    char_position = min(max(consumed, 0) // width, 15)
                    flags = block.number << 4 | char_position
                    if width == 2:
                        flags |= 0x80
                    header = bytes((kind, track, len(packs), flags))
                payload.append(byte)
                if len(payload) == 12:
                    packs.append(header + payload)
                    payload.clear()
                    if len(packs) > 253:
                        raise ValueError(
                            "CD-Text exceeds 253 text packs in one language"
                        )
            previous = value

        if payload:
            packs.append(header + payload.ljust(12, b"\0"))
        if len(packs) > 253:
            raise ValueError("CD-Text exceeds 253 text packs in one language")
    return packs


def encode_cdt(
    blocks: tuple[DiscTextBlock, ...],
    track_numbers: tuple[int, ...],
) -> bytes:
    """Author raw CD-Text packs; reject data the format cannot represent."""
    if (
        not track_numbers
        or any(type(n) is not int or not 1 <= n <= 99 for n in track_numbers)
        or track_numbers != tuple(range(track_numbers[0], track_numbers[-1] + 1))
    ):
        raise ValueError("CD-Text requires consecutive track numbers")
    if not 1 <= len(blocks) <= 8:
        raise ValueError("CD-Text requires one to eight language blocks")
    if len({block.number for block in blocks}) != len(blocks):
        raise ValueError("CD-Text language block numbers must be unique")

    groups = [(block, _text_packs(block, track_numbers)) for block in blocks]
    last_sequences = bytearray(8)
    languages = bytearray(8)
    for block, packs in groups:
        if not packs:
            raise ValueError("CD-Text language block contains no text")
        last_sequences[block.number] = len(packs) + 2
        languages[block.number] = block.language

    result = bytearray()
    for block, packs in sorted(groups, key=lambda group: group[0].number):
        counts = Counter(pack[0] for pack in packs)
        counts[0x8F] = 3
        size = bytes((block.encoding, track_numbers[0], track_numbers[-1], 0))
        size += bytes(counts[kind] for kind in range(0x80, 0x90))
        size += last_sequences + languages
        for index in range(3):
            packs.append(
                bytes((0x8F, index, len(packs), block.number << 4))
                + size[index * 12 : (index + 1) * 12]
            )
        for pack in packs:
            crc = binascii.crc_hqx(pack, 0) ^ 0xFFFF
            result.extend(pack + crc.to_bytes(2, "big"))
    return bytes(result)
