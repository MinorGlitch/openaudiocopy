"""A virtual disc with indices whose audio is known before it is read."""

from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, TrackIndex
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
)
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive

# Distinct sectors and distinct left/right words, including nonzero pregaps.
PCM = b"".join(bytes((sector, 0, 255 - sector, 255)) * 588 for sector in range(12))


def indexed_drive() -> VirtualDrive:
    tracks = (
        DiscTrack(
            1,
            SectorAddress(2),
            SectorAddress(8),
            indices=(
                TrackIndex(0, SectorAddress(0)),
                TrackIndex(1, SectorAddress(2)),
                TrackIndex(2, SectorAddress(4)),
            ),
        ),
        DiscTrack(
            2,
            SectorAddress(8),
            SectorAddress(12),
            indices=(
                TrackIndex(0, SectorAddress(6)),
                TrackIndex(1, SectorAddress(8)),
                TrackIndex(2, SectorAddress(10)),
            ),
        ),
    )
    return VirtualDrive(
        DiscLayout("index-fixture", tracks, SectorAddress(12)), MemoryPcm(PCM)
    )


def interval(start: int, end: int) -> SampleRange:
    return SampleRange(SampleFramePosition(start * 588), SampleFramePosition(end * 588))
