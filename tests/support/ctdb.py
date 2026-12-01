"""CTDB snapshots, accumulators and track checksums for verification tests."""

import json
import struct
import zlib
from dataclasses import replace
from pathlib import Path

from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, TrackIndex
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.units import SectorAddress
from openaudiocopy.core.verification.ctdb.disc import CTDBDisc, disc_geometry
from openaudiocopy.core.verification.ctdb.model import CTDBDatabase, CTDBSnapshot
from openaudiocopy.core.verification.ctdb.records import parse_database
from openaudiocopy.core.verification.ctdb.service import CTDBVerifier
from openaudiocopy.core.verification.lookup import LookupStatus
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive

CTDB_FIXTURES = Path(__file__).parents[1] / "fixtures" / "ctdb"
REFERENCE = json.loads((CTDB_FIXTURES / "reference.json").read_text())
RESPONSE_WITH_METADATA = (CTDB_FIXTURES / "with-metadata.xml").read_bytes()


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


def snapshot(source: VirtualDrive) -> CTDBSnapshot:
    disc = disc_geometry(source.layout)
    return CTDBSnapshot(
        disc, LookupStatus.AVAILABLE, "fixture", parse_database(response(), disc)
    )


def track_checksums(audio: bytes, disc: CTDBDisc, offset: int = 0) -> tuple[int, ...]:
    # Track CRC coverage excludes 5880 frames at the start of track 1;
    # trim 5880 + audio_length % 5880 at the end of the last audio track.
    boundaries = (5880, *(sector * 588 for sector in disc.offsets[1:]))
    ends = (*boundaries[1:], disc.frames - 5880 - disc.frames % 5880)
    return tuple(
        zlib.crc32(audio[(start + offset) * 4 : (end + offset) * 4])
        for start, end in zip(boundaries, ends, strict=True)
    )


def database(*, track_crcs: bool = True) -> CTDBDatabase:
    disc = disc_geometry(drive().layout)
    result = parse_database(response(), disc)
    if not track_crcs:
        return result
    return replace(
        result,
        entries=(
            replace(result.entries[0], track_crcs=track_checksums(pcm(83), disc)),
        ),
    )


def verifier(
    data: CTDBDatabase,
    passes: tuple[ReadPass, ...] = (ReadPass.COPY,),
) -> CTDBVerifier:
    return CTDBVerifier(
        drive().layout,
        (1, 2),
        passes,
        enabled=True,
        snapshot=CTDBSnapshot(data.disc, LookupStatus.AVAILABLE, "Fixture", data),
    )
