"""Synthetic audio and fixed CTDB responses."""

import json
import struct
from pathlib import Path

from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, TrackIndex
from openaudiocopy.core.models.units import SectorAddress
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive

REFERENCE = json.loads(Path(__file__).with_name("reference.json").read_text())
RESPONSE_WITH_METADATA = Path(__file__).with_name("with-metadata.xml").read_bytes()


def pcm(sectors: int, pregap: int = 0) -> bytes:
    state = 0x31415926
    output = bytearray()
    for _ in range((sectors + pregap) * 588):
        state ^= (state << 13) & 0xFFFFFFFF
        state ^= state >> 17
        state ^= (state << 5) & 0xFFFFFFFF
        output.extend(struct.pack("<I", state))
    return bytes(output)


def drive(index: int = 0) -> VirtualDrive:
    row = REFERENCE["rows"][index]
    gap, end = row["pregap"], row["pregap"] + row["sectors"]
    layout = DiscLayout(
        "ctdb-fixture",
        (
            DiscTrack(
                1,
                SectorAddress(gap),
                SectorAddress(gap + 20),
                indices=(TrackIndex(0, SectorAddress(0)),),
            ),
            DiscTrack(
                2,
                SectorAddress(gap + 20),
                SectorAddress(end),
                indices=(TrackIndex(0, SectorAddress(gap + 18)),),
            ),
        ),
        SectorAddress(end),
    )
    return VirtualDrive(layout, MemoryPcm(pcm(row["sectors"], gap)))


def response(
    index: int = 0, offset: int = 0, *, confidence: int = 9, identifier: int = 42
) -> bytes:
    row = REFERENCE["rows"][index]
    result = next(check for check in row["checks"] if check["offset"] == offset)
    return (
        '<ctdb xmlns="http://db.cuetools.net/ns/mmd-1.0#">'
        f'<entry id="{identifier}" confidence="{confidence}" crc32="{result["crc32"]}" '
        f'npar="16" stride="5880" syndrome="{result["syndrome"]}" '
        f'toc="0:20:{row["sectors"]}"/>'
        "</ctdb>"
    ).encode()
