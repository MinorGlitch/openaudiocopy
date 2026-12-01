"""CD-Text packs built independently of the reader, and a frozen CDT image."""

from collections import Counter
from pathlib import Path

from openaudiocopy.core.disc_metadata.cdt import encode_cdt
from openaudiocopy.core.disc_metadata.cdtext import DiscTextBlock, TextField
from support.writing import wave_file

FROZEN_CDT = bytes.fromhex(
    "80000000416c62756d004f6e65005477f670"
    "800201026f0000000000000000000000ebf3"
    "8f000200000102000200000000000000f133"
    "8f01030000000000000000030400000089e8"
    "8f02040000000000090000000000000067e1"
)


def image(root: Path, *, multilingual: bool = False) -> tuple[Path, bytes]:
    pcm = wave_file(root / "audio.wav", 600 * 588)
    cue = root / "audio.cue"
    cue.write_text(
        'CDTEXTFILE "text.cdt"\nFILE "audio.wav" WAVE\n'
        "TRACK 01 AUDIO\nINDEX 01 00:00:00\n"
        "TRACK 02 AUDIO\nINDEX 01 00:04:00\n",
    )
    text = FROZEN_CDT
    if multilingual:
        text = encode_cdt(
            (
                DiscTextBlock(0, 9, (TextField(0, "TITLE", "English album"),)),
                DiscTextBlock(
                    1,
                    15,
                    (
                        TextField(0, "TITLE", "Album français"),
                        TextField(1, "TITLE", "Un"),
                        TextField(2, "TITLE", "Deux"),
                    ),
                ),
            ),
            (1, 2),
        )
    (root / "text.cdt").write_bytes(text)
    return cue, pcm


Spec = tuple[int, int, int, bytes]


def cdtext_crc(data: bytes) -> bytes:
    register = 0
    for byte in data:
        register ^= byte << 8
        for _ in range(8):
            register <<= 1
            if register & 0x10000:
                register ^= 0x11021
    return (register ^ 0xFFFF).to_bytes(2, "big")


def _pack(kind: int, track: int, sequence: int, flags: int, payload: bytes) -> bytes:
    assert len(payload) <= 12
    data = bytes((kind, track, sequence, flags)) + payload.ljust(12, b"\0")
    return data + cdtext_crc(data)


def cdtext_block(
    specs: tuple[Spec, ...],
    *,
    number: int = 0,
    code: int = 0,
    language: int = 9,
    first: int = 1,
    last: int = 2,
) -> bytes:
    counts = Counter(spec[0] for spec in specs)
    counts[0x8F] = 3
    size = bytearray((code, first, last, 0))
    size.extend(counts[kind] for kind in range(0x80, 0x90))
    size.extend(bytes(16))
    size[20 + number] = len(specs) + 2
    size[28 + number] = language

    all_specs = specs + tuple(
        (0x8F, part, 0, bytes(size[part * 12 : (part + 1) * 12])) for part in range(3)
    )
    return b"".join(
        _pack(kind, track, sequence, (number << 4) | flags, payload)
        for sequence, (kind, track, flags, payload) in enumerate(all_specs)
    )


def cdtext_response(*blocks: bytes) -> bytes:
    packs = b"".join(blocks)
    return (len(packs) + 2).to_bytes(2, "big") + b"\0\0" + packs
