"""Independent CD-Text edge cases from libburn's format description."""

import binascii
from collections import Counter

from openaudiocopy.core.disc_metadata import parse_cd_text


def response(fields: tuple[tuple[int, int, bytes], ...], *, number: int = 0) -> bytes:
    counts = Counter(kind for kind, _, _ in fields)
    counts[0x8F] = 3
    size = bytearray((0, 1, 1, 0))
    size.extend(counts[kind] for kind in range(0x80, 0x90))
    size.extend(bytes(16))
    size[20 + number] = len(fields) + 2
    size[28 + number] = 9 if number == 0 else 15
    specs = fields + tuple(
        (0x8F, part, bytes(size[part * 12 : (part + 1) * 12])) for part in range(3)
    )
    packs = []
    for sequence, (kind, track, data) in enumerate(specs):
        body = bytes((kind, track, sequence, number << 4)) + data.ljust(12, b"\0")
        crc = binascii.crc_hqx(body, 0) ^ 0xFFFF
        packs.append(body + crc.to_bytes(2, "big"))
    payload = b"\0\0" + b"".join(packs)
    return len(payload).to_bytes(2, "big") + payload


def test_nonprintable_disc_identification_does_not_discard_valid_titles() -> None:
    # libburn/doc/cdtext.txt: type 0x86 is text-and-binary, ASCII, and may
    # be non-printable. It must not invalidate ordinary title/performer text.
    data = response(
        (
            (0x80, 0, b"Album\0Song\0"),
            (0x86, 0, b"ABC\x1fDEF\0"),
        )
    )
    parsed = parse_cd_text(data, (1,))
    assert parsed.blocks
    values = {(f.track, f.name): f.value for f in parsed.blocks[0].fields}
    assert values[0, "TITLE"] == "Album"
    assert values[1, "TITLE"] == "Song"


def test_damaged_block_header_cannot_poison_a_complete_other_language() -> None:
    english = bytearray(response(((0x80, 0, b"Album\0Song\0"),)))
    # Use a short title so the second language has no continued strings.
    french = response(((0x80, 0, b"CD\0Air\0"),), number=1)
    # The block selector is itself covered by CRC. Its corrupt value must not
    # make a complete, CRC-valid block appear corrupt as well.
    english[7] ^= 0x10
    packs = bytes(english[4:]) + french[4:]
    wire = (len(packs) + 2).to_bytes(2, "big") + b"\0\0" + packs
    parsed = parse_cd_text(wire, (1,))
    assert [block.number for block in parsed.blocks] == [1]
    assert {f.value for f in parsed.blocks[0].fields} == {"CD", "Air"}
