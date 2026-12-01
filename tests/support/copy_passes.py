"""A small virtual disc for Test and Copy passes."""

import struct

from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, TrackIndex
from openaudiocopy.core.models.units import SectorAddress
from openaudiocopy.devices.virtual import MemoryPcm, ReadFault, VirtualDrive

PCM = b"".join(struct.pack("<I", i * 2654435761 & 0xFFFFFFFF) for i in range(588 * 8))


def drive_for_test(
    *,
    faults: tuple[ReadFault, ...] = (),
    cache: bool = False,
    bypass: bool = True,
    c2: bool = True,
) -> VirtualDrive:
    layout = DiscLayout(
        "test-copy",
        (
            DiscTrack(1, SectorAddress(0), SectorAddress(4)),
            DiscTrack(
                2,
                SectorAddress(4),
                SectorAddress(8),
                indices=(TrackIndex(0, SectorAddress(3)),),
            ),
        ),
        SectorAddress(8),
    )
    return VirtualDrive(
        layout,
        MemoryPcm(PCM),
        faults=faults,
        caches_audio=cache,
        supports_cache_bypass=bypass,
        supports_c2=c2,
    )
