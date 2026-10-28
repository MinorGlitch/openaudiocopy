"""Freeze authored virtual-disc metadata independently of parsers and device faults."""

import binascii
import json
from collections import Counter
from pathlib import Path

from openaudiocopy.demo.catalog import ALBUMS, ARTIST, TITLES


def block(album: str, count: int, number: int, *, french: bool = False) -> list[bytes]:
    packs: list[bytes] = []
    titles = list(TITLES[:count])
    if french:
        titles[0] = "Lumière du matin"
    values = {
        0x80: ("Horizons ouverts" if french else album, *titles),
        0x81: (ARTIST, *((ARTIST,) * count)),
        0x83: ("A. Example", *(("A. Example",) * count)),
        0x8E: (
            "5901234123457",
            *(f"GBABC26{track:05d}" for track in range(1, count + 1)),
        ),
    }
    for kind, strings in values.items():
        for track, value in enumerate(strings):
            text = value.encode("iso8859-1") + b"\0"
            for offset in range(0, len(text), 12):
                header = bytes((kind, track, len(packs), number << 4 | min(offset, 15)))
                payload = text[offset : offset + 12].ljust(12, b"\0")
                packs.append(header + payload)
    return packs


def response(groups: tuple[list[bytes], ...], count: int) -> bytes:
    packets = []
    for number, packs in enumerate(groups):
        size = bytearray(36)
        size[1:3] = bytes((1, count))
        counts = Counter(pack[0] for pack in packs)
        for kind, amount in counts.items():
            size[4 + kind - 0x80] = amount
        size[19] = 3
        for index, group in enumerate(groups):
            size[20 + index] = len(group) + 2
            size[28 + index] = 0x09 if index == 0 else 0x0F
        complete = list(packs)
        for index in range(3):
            complete.append(
                bytes((0x8F, index, len(complete), number << 4))
                + size[index * 12 : (index + 1) * 12]
            )
        for packet in complete:
            crc = binascii.crc_hqx(packet, 0) ^ 0xFFFF
            packets.append(packet + crc.to_bytes(2, "big"))
    body = b"\0\0" + b"".join(packets)
    return len(body).to_bytes(2, "big") + body


def main() -> None:
    root = Path(__file__).resolve().parents[1] / "src/openaudiocopy/demo/data"
    for album in ALBUMS:
        count = len(album.seconds)
        english = block(album.title, count, 0)
        french = block(album.title, count, 1, french=True)
        (root / f"{album.key}.cdtext.bin").write_bytes(response((english,), count))
        (root / f"{album.key}.cdtext-languages.bin").write_bytes(
            response((english, french), count)
        )
        (root / f"{album.key}.codes.json").write_text(
            json.dumps(
                {
                    "catalog": "5901234123457",
                    "isrcs": {str(n): f"GBABC26{n:05d}" for n in range(1, count + 1)},
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )


if __name__ == "__main__":
    main()
