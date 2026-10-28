"""Generated PCM with fixed recovery expectations."""

import base64
import json
import struct
from pathlib import Path

from fixtures.ctdb.helpers import pcm

from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.units import SectorAddress
from openaudiocopy.core.repair.ctdb.records import RecoveryRecord, parse_recovery
from openaudiocopy.core.verification.ctdb.disc import CTDBDisc
from openaudiocopy.core.verification.ctdb.model import CTDBEntry
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive

DIRECTORY = Path(__file__).parent
REFERENCE = json.loads((DIRECTORY / "reference.json").read_text())
CHECKS = REFERENCE["rows"][0]["checks"]
DISC = CTDBDisc(0, (0, 20), 133)
ORIGINAL = pcm(133)
RECOVERY = (DIRECTORY / "recovery.bin").read_bytes()


def recovery() -> RecoveryRecord:
    row = next(row for row in CHECKS if row["offset"] == 0)
    entry = CTDBEntry(
        identifier=42,
        confidence=9,
        crc32=int(row["crc32"], 16),
        syndrome=struct.unpack("<16H", base64.b64decode(row["syndrome"])),
        recovery_url="http://p.cuetools.net/42",
        recovery_symbols=16,
    )
    return parse_recovery(RECOVERY, entry)


def response() -> bytes:
    row = next(row for row in CHECKS if row["offset"] == 0)
    return (
        '<ctdb xmlns="http://db.cuetools.net/ns/mmd-1.0#">'
        f'<entry id="42" confidence="9" crc32="{row["crc32"]}" '
        f'npar="16" stride="5880" syndrome="{row["syndrome"]}" '
        'hasparity="http://p.cuetools.net/42" toc="0:20:133"/>'
        "<metadata/></ctdb>"
    ).encode()


def damage(words: tuple[int, ...] = (13000, 24001, 59000, 59997, 99998)) -> bytes:
    data = bytearray(ORIGINAL)
    for index, word in enumerate(words):
        value = int.from_bytes(data[word * 2 : word * 2 + 2], "little")
        data[word * 2 : word * 2 + 2] = (value ^ (index + 137)).to_bytes(2, "little")
    return bytes(data)


def drive(data: bytes | None = None) -> VirtualDrive:
    layout = DiscLayout(
        "ctdb-repair-fixture",
        (
            DiscTrack(1, SectorAddress(0), SectorAddress(20)),
            DiscTrack(2, SectorAddress(20), SectorAddress(133)),
        ),
        SectorAddress(133),
    )
    return VirtualDrive(layout, MemoryPcm(data if data is not None else damage()))
