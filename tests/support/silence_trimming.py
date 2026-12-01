"""A virtual disc whose tracks begin and end in silence."""

import struct

from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, TrackIndex
from openaudiocopy.core.models.units import SectorAddress
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive

PCM = b"".join(
    struct.pack("<hh", *words) * 588
    for words in (
        (0, 0),
        (0, 0),
        (1, 0),
        (0, 0),
        (0, 0),
        (0, -3),
        (0, 0),
        (0, 0),
        (4, 5),
        (0, 0),
        (0, 0),
        (0, 0),
    )
)


def trim_drive(pcm: bytes = PCM) -> VirtualDrive:
    sectors = len(pcm) // 2352
    track = DiscTrack(
        1,
        SectorAddress(0),
        SectorAddress(sectors),
        indices=(TrackIndex(1, SectorAddress(0)), TrackIndex(2, SectorAddress(6))),
    )
    return VirtualDrive(
        DiscLayout("trim-fixture", (track,), SectorAddress(sectors)), MemoryPcm(pcm)
    )
