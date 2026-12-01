"""AccurateRip disc identifiers, synthetic responses and the drive they describe."""

import json
import struct
from pathlib import Path

from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, TrackIndex
from openaudiocopy.core.models.units import (
    SampleFrameCount,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
)
from openaudiocopy.core.pcm.accuraterip import AccurateRipDigest
from openaudiocopy.core.verification.accuraterip.disc import AccurateRipDiscId
from openaudiocopy.devices.virtual import MemoryPcm, ReadFault, VirtualDrive

DISC = AccurateRipDiscId(2, 0x12345678, 0x9ABCDEF0, 0x10203040)


def response(
    records: tuple[tuple[int, int, int], ...], disc: AccurateRipDiscId = DISC
) -> bytes:
    # Deliberately use literal format strings, independently of parser constants.
    return struct.pack("<BIII", disc.tracks, disc.id1, disc.id2, disc.cddb) + b"".join(
        struct.pack("<BII", *record) for record in records
    )


def digest(
    v1: int = 0x1234, v2: int = 0x5678, *, missing: int = 0
) -> AccurateRipDigest:
    return AccurateRipDigest(
        v1,
        v2,
        SampleFrameCount(8),
        SampleRange(SampleFramePosition(0), SampleFramePosition(8)),
        SampleFrameCount(missing),
    )


FIXTURES = Path(__file__).parents[1] / "fixtures/accuraterip"


REFERENCE = json.loads((FIXTURES / "extraction.json").read_text())["discs"][0]


RESPONSE = bytes.fromhex(REFERENCE["response_hex"])


FRAMES = 24 * 588


TOTAL = 3 * FRAMES


def pcm(start: int, end: int) -> bytes:
    return b"".join(
        struct.pack("<I", ((0x9E3779B9 * (i + 1)) ^ 0x5A5A5A5A) & 0xFFFFFFFF)
        for i in range(start, end)
    )


def disc(correction: int = 0, *, faults: tuple[ReadFault, ...] = ()) -> VirtualDrive:
    tracks = (
        DiscTrack(1, SectorAddress(0), SectorAddress(24)),
        DiscTrack(
            2,
            SectorAddress(24),
            SectorAddress(48),
            indices=(TrackIndex(0, SectorAddress(22)),),
        ),
        DiscTrack(
            3,
            SectorAddress(48),
            SectorAddress(72),
            indices=(TrackIndex(0, SectorAddress(46)),),
        ),
    )

    # A drive sample at address i contains original disc sample i - correction.
    return VirtualDrive(
        DiscLayout("gap-disc", tracks, SectorAddress(72)),
        MemoryPcm(pcm(-correction, TOTAL - correction)),
        faults=faults,
    )
